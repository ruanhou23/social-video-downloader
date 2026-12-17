#!/usr/bin/env python3
"""Tải video từ các nền tảng mạng xã hội lớn bằng yt-dlp.

Chỉ tải nội dung của chính bạn, nội dung được cấp phép hoặc nền tảng cho phép tải.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

PLATFORMS = {
    "youtube.com": "YouTube", "youtu.be": "YouTube", "youtube-nocookie.com": "YouTube",
    "tiktok.com": "TikTok",
    "facebook.com": "Facebook", "fb.watch": "Facebook", "fb.com": "Facebook",
    "instagram.com": "Instagram",
    "twitter.com": "X/Twitter", "x.com": "X/Twitter",
    "threads.net": "Threads", "threads.com": "Threads",
    "reddit.com": "Reddit", "redd.it": "Reddit",
    "vimeo.com": "Vimeo",
    "dailymotion.com": "Dailymotion", "dai.ly": "Dailymotion",
    "twitch.tv": "Twitch",
    "bilibili.com": "Bilibili", "b23.tv": "Bilibili",
}

QUALITY_FORMATS = {
    "best": "bv*+ba/b",
    "1080": "bv*[height<=1080]+ba/b[height<=1080]",
    "720": "bv*[height<=720]+ba/b[height<=720]",
    "480": "bv*[height<=480]+ba/b[height<=480]",
    "360": "bv*[height<=360]+ba/b[height<=360]",
    "audio": "ba/b",
}


def detect_platform(url: str) -> str:
    host = (urlparse(url.strip()).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    for domain, name in PLATFORMS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return "Khác (yt-dlp hỗ trợ 1000+ trang)"


def valid_url(url: str) -> bool:
    p = urlparse(url.strip())
    return p.scheme in ("http", "https") and bool(p.netloc)


def ensure_tools(auto_install: bool = True) -> dict:
    """Kiểm tra yt-dlp + ffmpeg; tự cài/cập nhật yt-dlp qua pip nếu thiếu."""
    status = {"yt_dlp": shutil.which("yt-dlp"), "ffmpeg": shutil.which("ffmpeg")}
    if not status["yt_dlp"] and auto_install:
        print("Chưa có yt-dlp, đang cài bằng pip...")
        subprocess.run([sys.executable, "-m", "pip", "install", "--user", "-U", "yt-dlp"],
                       check=False)
        status["yt_dlp"] = shutil.which("yt-dlp")
    if not status["ffmpeg"]:
        print("CẢNH BÁO: chưa có ffmpeg — video chất lượng cao (ghép hình+tiếng) "
              "và chuyển MP3 có thể lỗi. Cài ffmpeg: https://ffmpeg.org/download.html")
    return status


def update_ytdlp() -> None:
    subprocess.run([sys.executable, "-m", "pip", "install", "--user", "-U", "yt-dlp"],
                   check=False)


def build_command(url: str, out_dir: Path, quality: str = "best", fmt: str = "mp4",
                  playlist: bool = False, subtitles: bool = False,
                  cookies_browser: str | None = None, info_only: bool = False) -> list[str]:
    cmd = [shutil.which("yt-dlp") or "yt-dlp", "--no-warnings", "--newline"]
    if info_only:
        cmd += ["--dump-single-json", "--no-playlist"]
    else:
        cmd += ["-f", QUALITY_FORMATS[quality],
                "-o", str(out_dir / "%(title).150B [%(id)s].%(ext)s"),
                "--restrict-filenames"]
        if fmt == "mp3" or quality == "audio":
            cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
        else:
            cmd += ["--merge-output-format", "mp4"]
        if subtitles:
            cmd += ["--write-subs", "--write-auto-subs",
                    "--sub-langs", "vi,en", "--convert-subs", "srt"]
        cmd += ["--yes-playlist" if playlist else "--no-playlist"]
    if cookies_browser:
        cmd += ["--cookies-from-browser", cookies_browser]
    cmd.append(url)
    return cmd


def download(url: str, out_dir: Path, **kw) -> int:
    if not valid_url(url):
        print(f"Link không hợp lệ: {url}")
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"[{detect_platform(url)}] {url}")
    proc = subprocess.Popen(build_command(url, out_dir, **kw),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    assert proc.stdout
    for line in proc.stdout:
        print(line, end="")
    return proc.wait()


def metadata(url: str, cookies_browser: str | None = None) -> dict:
    cmd = build_command(url, Path("."), info_only=True, cookies_browser=cookies_browser)
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=120)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip()[-500:] or "yt-dlp lỗi")
    data = json.loads(out.stdout)
    return {"title": data.get("title"), "uploader": data.get("uploader"),
            "duration": data.get("duration"), "platform": detect_platform(url),
            "extractor": data.get("extractor_key")}


def read_batch(path: Path) -> list[str]:
    urls = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            urls.append(line)
    return urls


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Tải video mạng xã hội (YouTube, TikTok, Facebook, Instagram, "
                    "X, Threads, Reddit, Vimeo, Dailymotion, Twitch, Bilibili...) "
                    "bằng yt-dlp. Chỉ tải nội dung của bạn/được phép.")
    ap.add_argument("urls", nargs="*", help="Link video (nhiều link cách nhau khoảng trắng)")
    ap.add_argument("-o", "--output", default="downloads", help="Thư mục lưu (mặc định downloads)")
    ap.add_argument("-q", "--quality", choices=list(QUALITY_FORMATS), default="best",
                    help="Chất lượng: best/1080/720/480/360/audio")
    ap.add_argument("--format", choices=["mp4", "mp3"], default="mp4", help="Định dạng ra")
    ap.add_argument("--playlist", action="store_true", help="Tải cả playlist (mặc định chỉ 1 video)")
    ap.add_argument("--subs", action="store_true", help="Tải phụ đề vi/en kèm theo (.srt)")
    ap.add_argument("--batch", help="File .txt chứa nhiều link, mỗi dòng 1 link")
    ap.add_argument("--cookies-browser", choices=["chrome", "edge", "firefox", "brave", "opera"],
                    help="Lấy cookie từ trình duyệt (cho nội dung bạn đã đăng nhập/của bạn)")
    ap.add_argument("--info", action="store_true", help="Chỉ xem thông tin, không tải")
    ap.add_argument("--update", action="store_true", help="Cập nhật yt-dlp rồi thoát")
    ap.add_argument("--web", action="store_true", help="Mở giao diện web local")
    ap.add_argument("--port", type=int, default=8765, help="Cổng giao diện web")
    args = ap.parse_args(argv)

    if args.update:
        update_ytdlp()
        return 0
    if args.web:
        from webui import serve
        serve(args.port)
        return 0

    urls = list(args.urls)
    if args.batch:
        urls += read_batch(Path(args.batch))
    if not urls:
        ap.print_help()
        return 2

    ensure_tools()
    if args.info:
        for url in urls:
            try:
                print(json.dumps(metadata(url, args.cookies_browser), ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                print(f"Lỗi {url}: {e}")
        return 0

    failed = 0
    for url in urls:
        rc = download(url, Path(args.output), quality=args.quality, fmt=args.format,
                      playlist=args.playlist, subtitles=args.subs,
                      cookies_browser=args.cookies_browser)
        failed += rc != 0
    print(f"Xong: {len(urls) - failed}/{len(urls)} link thành công. Lưu tại {args.output}/")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
