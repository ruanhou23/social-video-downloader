#!/usr/bin/env python3
"""Giao diện web local: chọn nơi lưu, thanh tiến trình, thư viện kết quả.
Chạy: python downloader.py --web"""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from downloader import QUALITY_FORMATS, build_command, detect_platform, ensure_tools, valid_url

CONFIG_PATH = Path.home() / ".social-video-downloader.json"
MEDIA_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".mp3", ".m4a", ".wav", ".ogg"}
JOBS: dict[str, dict] = {}
JOB_QUEUE: queue.Queue = queue.Queue()
_LOCK = threading.Lock()

PROGRESS_RE = re.compile(
    r"\[download\]\s+(?P<percent>[\d.]+)%\s+of\s+~?\s*(?P<total>[\d.]+\s*\w+)"
    r"(?:\s+at\s+(?P<speed>[\d.]+\s*\w+/s|Unknown speed))?"
    r"(?:\s+ETA\s+(?P<eta>[\d:]+|Unknown))?")


def parse_progress(line: str) -> dict | None:
    """Parse dòng tiến trình yt-dlp: [download] 45.2% of 10.00MiB at 2.00MiB/s ETA 00:03"""
    m = PROGRESS_RE.search(line)
    if not m:
        if "[download] 100%" in line or "has already been downloaded" in line:
            return {"percent": 100.0, "speed": "", "eta": "00:00", "total": ""}
        return None
    return {"percent": float(m.group("percent")), "total": m.group("total") or "",
            "speed": m.group("speed") or "", "eta": m.group("eta") or ""}


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def default_out() -> str:
    return load_config().get("out") or str(Path.home() / "Downloads" / "social-video-downloader")


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n} B"


def history_path(out_dir: Path) -> Path:
    return out_dir / ".download-history.json"


def load_history(out_dir: Path) -> dict:
    try:
        return json.loads(history_path(out_dir).read_text(encoding="utf-8"))
    except Exception:
        return {}


def record_history(out_dir: Path, filename: str, data: dict) -> None:
    hist = load_history(out_dir)
    hist[filename] = {"url": data.get("url"), "quality": data.get("quality", "best"),
                      "format": data.get("format", "mp4"), "at": int(time.time())}
    try:
        history_path(out_dir).write_text(json.dumps(hist, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    except Exception:
        pass


def list_library(out_dir: Path) -> list[dict]:
    if not out_dir.is_dir():
        return []
    hist = load_history(out_dir)
    items = []
    for p in sorted(out_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.is_file() and p.suffix.lower() in MEDIA_EXTS:
            st = p.stat()
            items.append({
                "name": p.name, "path": str(p), "size": st.st_size,
                "size_human": human_size(st.st_size),
                "date": time.strftime("%d/%m/%Y %H:%M", time.localtime(st.st_mtime)),
                "is_video": p.suffix.lower() not in {".mp3", ".m4a", ".wav", ".ogg"},
                "url": (hist.get(p.name) or {}).get("url"),
                "quality": (hist.get(p.name) or {}).get("quality"),
                "format": (hist.get(p.name) or {}).get("format"),
            })
    return items


def safe_media_path(raw: str, out_dir: Path) -> Path | None:
    """Chỉ cho phép file media nằm trong thư mục lưu (chống path traversal)."""
    try:
        p = Path(unquote(raw)).resolve()
        base = out_dir.resolve()
        if base not in p.parents and p.parent != base:
            return None
        if p.suffix.lower() not in MEDIA_EXTS or not p.is_file():
            return None
        return p
    except Exception:
        return None


def make_thumbnail(video: Path) -> Path | None:
    cache = video.parent / ".thumbs"
    thumb = cache / (video.stem + ".jpg")
    if thumb.is_file() and thumb.stat().st_mtime >= video.stat().st_mtime:
        return thumb
    try:
        cache.mkdir(exist_ok=True)
        r = subprocess.run(
            ["ffmpeg", "-y", "-ss", "1", "-i", str(video), "-frames:v", "1",
             "-vf", "scale=320:-2", str(thumb)],
            capture_output=True, timeout=30)
        return thumb if r.returncode == 0 and thumb.is_file() else None
    except Exception:
        return None


def browse_folder() -> str | None:
    """Hộp chọn thư mục của hệ điều hành (tkinter), chạy local."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(title="Chọn thư mục lưu video",
                                         initialdir=default_out())
        root.destroy()
        return chosen or None
    except Exception:
        return None


def open_folder(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except Exception:
        return False


def worker() -> None:
    while True:
        job_id, data = JOB_QUEUE.get()
        job = JOBS[job_id]
        job["status"] = "downloading"
        out_dir = Path(data.get("out") or default_out())
        out_dir.mkdir(parents=True, exist_ok=True)
        before = {p.name for p in out_dir.iterdir() if p.is_file()}
        cmd = build_command(data["url"], out_dir, quality=data.get("quality", "best"),
                            fmt=data.get("format", "mp4"), playlist=bool(data.get("playlist")),
                            subtitles=bool(data.get("subs")),
                            cookies_browser=data.get("cookies"))
        job["log"] = f"[{detect_platform(data['url'])}] {data['url']}\n"
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace")
            assert proc.stdout
            for line in proc.stdout:
                job["log"] = (job["log"] + line)[-8000:]
                prog = parse_progress(line)
                if prog:
                    job.update(prog)
                if "[Merger]" in line or "[ExtractAudio]" in line:
                    job["percent"] = 99.0
                    job["stage"] = "Đang ghép/chuyển đổi..."
            rc = proc.wait()
        except Exception as e:  # noqa: BLE001
            rc, job["log"] = 1, job["log"] + f"\nLỗi: {e}"
        new_files = [p.name for p in out_dir.iterdir()
                     if p.is_file() and p.name not in before
                     and p.suffix.lower() in MEDIA_EXTS]
        for name in new_files:
            record_history(out_dir, name, data)
        job["files"] = new_files
        job["percent"] = 100.0 if rc == 0 else job.get("percent", 0)
        job["status"] = "done" if rc == 0 else "error"
        job["done"] = True
        job["log"] += f"\n{'XONG' if rc == 0 else 'LỖI'} — lưu tại {out_dir}"
        JOB_QUEUE.task_done()


threading.Thread(target=worker, daemon=True).start()

PAGE = r"""<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Ken Downloader — Tải Video Mạng Xã Hội</title>
<style>
*{box-sizing:border-box}html{scroll-behavior:smooth}
:root{--bg:#070b14;--panel:#0e1626;--panel2:#121e33;--line:#22314d;--text:#eef3fb;--muted:#93a4bd;--teal:#14d8b5;--cyan:#22b8f0;--orange:#ff8a3d;--red:#ff5470;--radius:18px}
body{margin:0;font-family:Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--text);background:radial-gradient(900px 500px at 15% -10%,rgba(20,216,181,.18),transparent 60%),radial-gradient(900px 500px at 90% -10%,rgba(255,138,61,.15),transparent 60%),var(--bg);min-height:100vh}
a{color:var(--cyan)}button{font:inherit;cursor:pointer}
.wrap{max-width:1120px;margin:0 auto;padding:0 20px 56px}
header{position:sticky;top:0;z-index:20;backdrop-filter:blur(14px);background:rgba(7,11,20,.78);border-bottom:1px solid rgba(34,49,77,.7)}
.hbar{max-width:1120px;margin:0 auto;padding:14px 20px;display:flex;align-items:center;gap:14px}
.logo{width:46px;height:46px;border-radius:14px;display:grid;place-items:center;background:linear-gradient(135deg,var(--teal),var(--cyan) 55%,var(--orange));box-shadow:0 10px 28px rgba(20,216,181,.35);flex:none}
.logo svg{width:26px;height:26px;fill:#04121a}
.brand b{font-size:19px;letter-spacing:.2px}.brand span{display:block;font-size:12.5px;color:var(--muted);margin-top:1px}
.hsp{flex:1}.badge{font-size:12px;color:#b9f5e8;border:1px solid rgba(20,216,181,.45);background:rgba(20,216,181,.1);padding:6px 11px;border-radius:999px;white-space:nowrap}
.hero{text-align:center;padding:52px 0 8px}
.hero h1{font-size:clamp(32px,5.4vw,54px);line-height:1.08;margin:0 0 14px;font-weight:850;letter-spacing:-.02em}
.hero h1 em{font-style:normal;background:linear-gradient(90deg,var(--teal),var(--cyan),var(--orange));-webkit-background-clip:text;background-clip:text;color:transparent}
.hero p{color:var(--muted);font-size:16.5px;margin:0 auto;max-width:640px;line-height:1.55}
.panel{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:24px;padding:24px;margin-top:30px;box-shadow:0 24px 60px rgba(0,0,0,.42)}
.tabs{display:flex;gap:8px;background:rgba(7,11,20,.55);border:1px solid var(--line);padding:6px;border-radius:999px;width:max-content;max-width:100%;margin:0 auto 22px}
.tabs button{border:0;background:transparent;color:var(--muted);padding:10px 22px;border-radius:999px;font-weight:700;transition:.2s;white-space:nowrap}
.tabs button.on{background:linear-gradient(90deg,var(--teal),var(--cyan));color:#03202a;box-shadow:0 8px 22px rgba(34,184,240,.35)}
.paste{display:flex;gap:10px;background:#0a1220;border:1.5px solid var(--line);border-radius:18px;padding:8px;transition:.2s}
.paste:focus-within{border-color:var(--teal);box-shadow:0 0 0 4px rgba(20,216,181,.15)}
.paste input{flex:1;min-width:0;background:transparent;border:0;outline:0;color:var(--text);font-size:16.5px;padding:10px 12px}
.paste input::placeholder{color:#61748f}
.btn{border:0;border-radius:13px;padding:12px 20px;font-weight:800;color:#03202a;background:linear-gradient(90deg,var(--teal),var(--cyan));transition:.18s;white-space:nowrap}
.btn:hover{transform:translateY(-1px);box-shadow:0 12px 26px rgba(20,216,181,.35)}
.btn:active{transform:none}
.ghost{background:#16233a;color:var(--text);border:1px solid var(--line);border-radius:12px;padding:11px 16px;font-weight:650;transition:.18s}
.ghost:hover{border-color:var(--cyan);color:#fff}
.chips{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin:18px 0 4px}
.chip{font-size:13px;font-weight:650;color:var(--muted);border:1px solid var(--line);background:rgba(18,30,51,.7);padding:7px 13px;border-radius:999px;transition:.2s}
.chip.hit{color:#03202a;background:linear-gradient(90deg,var(--teal),var(--cyan));border-color:transparent;transform:scale(1.07);box-shadow:0 8px 20px rgba(20,216,181,.35)}
.detect{min-height:22px;text-align:center;font-size:14px;color:var(--teal);font-weight:700;margin-top:10px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-top:18px}
.lbl{font-size:13px;font-weight:800;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);margin:0 0 10px}
.cards{display:grid;grid-template-columns:repeat(3,1fr);gap:9px}
.cards.two{grid-template-columns:1fr 1fr}
.card{border:1.5px solid var(--line);background:#0a1220;border-radius:15px;padding:14px 8px;text-align:center;cursor:pointer;transition:.18s;color:var(--muted)}
.card b{display:block;font-size:17px;color:var(--text);margin-bottom:3px}
.card span{font-size:12px}
.card:hover{border-color:#35507a;transform:translateY(-1px)}
.card.on{border-color:var(--teal);background:rgba(20,216,181,.1);color:#b9f5e8;box-shadow:0 0 0 3px rgba(20,216,181,.12)}
.card.on b{color:var(--teal)}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.savebar{display:flex;gap:10px;margin-top:18px;flex-wrap:wrap}
.savebar .field{flex:1;min-width:220px;display:flex;align-items:center;gap:9px;background:#0a1220;border:1.5px solid var(--line);border-radius:14px;padding:0 14px}
.savebar input{flex:1;min-width:0;background:transparent;border:0;outline:0;color:var(--text);padding:13px 0;font-size:14.5px}
.opts{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px;align-items:center}
.tgl{display:flex;align-items:center;gap:9px;border:1px solid var(--line);background:#0a1220;border-radius:999px;padding:9px 15px 9px 11px;font-size:14px;font-weight:650;cursor:pointer;color:var(--muted);transition:.18s}
.tgl input{display:none}
.tgl i{width:36px;height:20px;border-radius:999px;background:#24344f;position:relative;transition:.2s;flex:none}
.tgl i:after{content:"";position:absolute;top:3px;left:3px;width:14px;height:14px;border-radius:50%;background:#93a4bd;transition:.2s}
.tgl:has(input:checked){color:#b9f5e8;border-color:rgba(20,216,181,.55)}
.tgl:has(input:checked) i{background:var(--teal)}
.tgl:has(input:checked) i:after{left:19px;background:#03202a}
select{background:#0a1220;color:var(--text);border:1.5px solid var(--line);border-radius:999px;padding:10px 15px;font:inherit;font-size:14px;font-weight:650;outline:0}
h3.sec{font-size:17px;margin:30px 0 12px;display:flex;align-items:center;gap:9px}
h3.sec:before{content:"";width:4px;height:19px;border-radius:3px;background:linear-gradient(var(--teal),var(--orange))}
.job{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:var(--radius);padding:17px 19px;margin:11px 0;animation:rise .35s ease}
@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.job .top{display:flex;gap:10px;align-items:center;min-width:0}
.ptag{font-size:12px;font-weight:850;color:#03202a;background:linear-gradient(90deg,var(--teal),var(--cyan));padding:4px 10px;border-radius:999px;flex:none}
.job .u{color:var(--muted);font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.job .pct{margin-left:auto;font-size:21px;font-weight:850;color:var(--teal);flex:none}
.bar{height:12px;background:#0a1220;border:1px solid var(--line);border-radius:999px;overflow:hidden;margin:13px 0 9px}
.bar>div{height:100%;border-radius:999px;background:linear-gradient(90deg,var(--teal),var(--cyan),var(--orange));background-size:200% 100%;transition:width .45s ease;position:relative}
.job.active .bar>div{animation:flow 1.4s linear infinite}
@keyframes flow{to{background-position:200% 0}}
.meta{font-size:13px;color:var(--muted);display:flex;gap:14px;flex-wrap:wrap}
.meta b{color:var(--text)}
.st-done{color:var(--teal)!important}.st-error{color:var(--red)!important}
pre#log{background:#05080f;border:1px solid var(--line);border-radius:15px;padding:15px;height:150px;overflow:auto;white-space:pre-wrap;font-size:12.5px;color:#8fb8a8;margin:14px 0 0}
.libhead{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.libhead .meta{margin-left:auto}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(248px,1fr));gap:16px;margin-top:18px}
.vcard{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:var(--radius);overflow:hidden;transition:.2s;animation:rise .35s ease}
.vcard:hover{transform:translateY(-3px);border-color:#35507a;box-shadow:0 18px 40px rgba(0,0,0,.45)}
.thumb{position:relative;aspect-ratio:16/9;background:#05080f;cursor:pointer}
.thumb img{width:100%;height:100%;object-fit:cover;display:block}
.thumb .play{position:absolute;inset:0;display:grid;place-items:center;background:rgba(4,10,18,.28);opacity:0;transition:.2s}
.vcard:hover .play{opacity:1}
.play span{width:54px;height:54px;border-radius:50%;background:linear-gradient(135deg,var(--teal),var(--cyan));display:grid;place-items:center;color:#03202a;font-size:20px;box-shadow:0 12px 30px rgba(0,0,0,.5)}
.audioic{height:100%;display:grid;place-items:center;font-size:52px;background:radial-gradient(300px 160px at 50% 40%,rgba(255,138,61,.25),transparent)}
.vbody{padding:14px 15px 15px}
.vname{font-size:13.5px;font-weight:650;line-height:1.45;word-break:break-all;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;min-height:39px}
.vmeta{font-size:12.5px;color:var(--muted);margin:7px 0 12px}
.vacts{display:flex;gap:7px}.vacts button{flex:1;padding:9px 4px;font-size:13px}
.danger:hover{border-color:var(--red);color:#ffb3c0}
#player video,#player audio{width:100%;max-height:72vh;background:#000;border-radius:var(--radius);border:1px solid var(--line)}
#player p{font-weight:700;word-break:break-all}
.empty{text-align:center;color:var(--muted);padding:52px 16px;border:1.5px dashed var(--line);border-radius:var(--radius);grid-column:1/-1}
.empty .big{font-size:44px;margin-bottom:10px}
.note{margin-top:26px;text-align:center;color:#61748f;font-size:13px;line-height:1.6}
#toast{position:fixed;left:50%;bottom:26px;transform:translate(-50%,80px);background:#16233a;border:1px solid var(--teal);color:var(--text);padding:13px 20px;border-radius:14px;font-weight:700;box-shadow:0 18px 44px rgba(0,0,0,.55);transition:.3s;z-index:50;max-width:92vw;text-align:center}
#toast.show{transform:translate(-50%,0)}
@media(max-width:760px){.grid2{grid-template-columns:1fr}.hero{padding-top:34px}.panel{padding:18px 15px}.paste{flex-direction:column}.paste .btn{width:100%}.badge{display:none}.cards{grid-template-columns:repeat(3,1fr)}}
@media(max-width:430px){.cards{grid-template-columns:repeat(2,1fr)}.tabs button{padding:10px 15px}}
</style></head><body>
<header><div class="hbar">
<div class="logo"><svg viewBox="0 0 24 24"><path d="M12 2a2 2 0 0 1 2 2v9.17l2.59-2.58a2 2 0 1 1 2.82 2.82l-6 6a2 2 0 0 1-2.82 0l-6-6a2 2 0 1 1 2.82-2.82L10 13.17V4a2 2 0 0 1 2-2zM4 19h16a2 2 0 1 1 0 4H4a2 2 0 1 1 0-4z" transform="scale(.92)"/></svg></div>
<div class="brand"><b>Ken Downloader</b><span>Tải video mạng xã hội chỉ bằng link</span></div>
<div class="hsp"></div><div class="badge">Miễn phí · Chạy trên máy bạn</div>
</div></header>
<div class="wrap">
<section class="hero">
<h1>Dán link, <em>tải video</em><br>trong vài giây</h1>
<p>YouTube, TikTok, Facebook, Instagram và hơn 1000 trang khác. Chọn chất lượng, chọn nơi lưu, xem tiến trình trực tiếp.</p>
</section>
<div class="panel">
<div class="tabs"><button id="tabDl" class="on" onclick="show('dl')">⬇ Tải video</button>
<button id="tabLib" onclick="show('lib')">▦ Kết quả đã tải</button></div>
<section id="dl">
<div class="paste"><input id="url" placeholder="Dán link video vào đây…" autocomplete="off" spellcheck="false">
<button class="btn" onclick="go()">Tải ngay</button></div>
<div class="chips" id="chips"></div>
<div class="detect" id="detect"></div>
<div class="grid2">
<div><p class="lbl">Chất lượng</p><div class="cards" id="qCards"></div></div>
<div><p class="lbl">Định dạng</p><div class="cards two" id="fCards"></div>
<div class="opts">
<label class="tgl"><input type="checkbox" id="playlist"><i></i>Cả playlist</label>
<label class="tgl"><input type="checkbox" id="subs"><i></i>Phụ đề</label>
<select id="cookies" title="Cookie trình duyệt cho video cần đăng nhập">
<option value="">Không cookie</option><option value="chrome">Cookie Chrome</option>
<option value="edge">Cookie Edge</option><option value="firefox">Cookie Firefox</option>
<option value="brave">Cookie Brave</option></select>
</div></div>
</div>
<div class="savebar">
<div class="field"><span>📁</span><input id="out" title="Thư mục lưu" placeholder="Thư mục lưu video"></div>
<button class="ghost" onclick="browse()">Chọn thư mục</button>
<button class="ghost" onclick="openFolder()">Mở thư mục</button>
</div>
<div id="jobsWrap" style="display:none"><h3 class="sec">Tiến trình tải</h3><div id="jobs"></div></div>
<pre id="log">Chỉ tải nội dung của chính bạn, nội dung được cấp phép hoặc nền tảng cho phép tải.</pre>
</section>
<section id="lib" style="display:none">
<div class="libhead"><button class="btn" onclick="loadLib()">↻ Làm mới</button>
<button class="ghost" onclick="openFolder()">Mở thư mục lưu</button>
<span id="libInfo" class="meta"></span></div>
<div id="player" style="margin-top:16px"></div>
<div class="grid" id="grid"></div>
</section>
</div>
<p class="note">Ken Downloader chạy hoàn toàn trên máy của bạn, không gửi link đi đâu khác.<br>
Chỉ tải nội dung của chính bạn, nội dung được cấp phép hoặc nền tảng cho phép tải. Tôn trọng bản quyền.</p>
</div>
<div id="toast"></div>
<script>
const $=id=>document.getElementById(id);
const PLATFORMS=[["YouTube",["youtube.com","youtu.be"]],["TikTok",["tiktok.com"]],
["Facebook",["facebook.com","fb.watch"]],["Instagram",["instagram.com"]],
["X / Twitter",["x.com","twitter.com"]],["Threads",["threads.net","threads.com"]],
["Reddit",["reddit.com"]],["Vimeo",["vimeo.com"]],["Dailymotion",["dailymotion.com","dai.ly"]],
["Twitch",["twitch.tv"]],["Bilibili",["bilibili.com","b23.tv"]]];
const QUALITIES=[["best","Tốt nhất","cao nhất có thể"],["1080","1080p","Full HD"],
["720","720p","HD · nhẹ"],["480","480p","tiết kiệm"],["360","360p","rất nhẹ"],
["audio","Chỉ tiếng","MP3 chất lượng cao"]];
const FORMATS=[["mp4","MP4","video + tiếng"],["mp3","MP3","chỉ âm thanh"]];
let quality="best",format="mp4";
function esc(s){return String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]))}
function toast(msg){const t=$("toast");t.textContent=msg;t.classList.add("show");
clearTimeout(t._h);t._h=setTimeout(()=>t.classList.remove("show"),3200)}
$("chips").innerHTML=PLATFORMS.map(p=>`<span class="chip" data-p="${p[0]}">${p[0]}</span>`).join("")
+'<span class="chip" data-p="Khác">1000+ trang khác</span>';
function detectPlatform(url){let host="";try{host=new URL(url.trim()).hostname.toLowerCase().replace(/^www\./,"")}catch(e){return null}
for(const[name,domains]of PLATFORMS)for(const d of domains)if(host===d||host.endsWith("."+d))return name;
return host?"Khác":null}
$("url").addEventListener("input",()=>{const p=detectPlatform($("url").value);
document.querySelectorAll(".chip").forEach(c=>c.classList.toggle("hit",c.dataset.p===p));
$("detect").textContent=p?("✓ Đã nhận diện: "+(p==="Khác"?"trang được yt-dlp hỗ trợ":p)):""});
$("url").addEventListener("keydown",e=>{if(e.key==="Enter")go()});
function renderCards(){$("qCards").innerHTML=QUALITIES.map(q=>
`<div class="card ${quality===q[0]?"on":""}" onclick="quality='${q[0]}';renderCards()"><b>${q[1]}</b><span>${q[2]}</span></div>`).join("");
$("fCards").innerHTML=FORMATS.map(f=>
`<div class="card ${format===f[0]?"on":""}" onclick="format='${f[0]}';renderCards()"><b>${f[1]}</b><span>${f[2]}</span></div>`).join("")}
renderCards();
function show(t){$("dl").style.display=t=="dl"?"":"none";$("lib").style.display=t=="lib"?"":"none";
$("tabDl").className=t=="dl"?"on":"";$("tabLib").className=t=="lib"?"on":"";if(t=="lib")loadLib()}
async function init(){const c=await(await fetch("/api/config")).json();$("out").value=c.out}
async function browse(){const r=await(await fetch("/api/browse-folder",{method:"POST"})).json();
if(r.path){$("out").value=r.path;saveCfg();toast("Đã chọn thư mục lưu")}else toast("Không mở được hộp chọn thư mục, hãy dán đường dẫn vào ô nơi lưu.")}
async function saveCfg(){await fetch("/api/config",{method:"POST",headers:{"Content-Type":"application/json"},
body:JSON.stringify({out:$("out").value})})}
async function openFolder(){await saveCfg();await fetch("/api/open-folder",{method:"POST",
headers:{"Content-Type":"application/json"},body:JSON.stringify({out:$("out").value})})}
async function go(urlOverride,qOverride,fOverride){await saveCfg();
const url=(urlOverride||$("url").value).trim();
if(!url){toast("Hãy dán link video trước đã");$("url").focus();return}
const body={url,quality:qOverride||quality,format:fOverride||format,out:$("out").value,
playlist:$("playlist").checked,subs:$("subs").checked,cookies:$("cookies").value||null};
const r=await fetch("/api/download",{method:"POST",headers:{"Content-Type":"application/json"},
body:JSON.stringify(body)});const j=await r.json();
if(j.error)toast(j.error);else{show("dl");toast("Đã thêm vào hàng đợi tải");poll()}}
const statusVi={queued:"Đang chờ trong hàng đợi",downloading:"Đang tải",done:"Hoàn thành ✓",error:"Lỗi ✕"};
let wasActive=false;
async function poll(){let jobs=[];try{jobs=await(await fetch("/api/jobs")).json()}catch(e){}
$("jobsWrap").style.display=jobs.length?"":"none";
$("jobs").innerHTML=jobs.slice().reverse().map(j=>`<div class="job ${j.done?"":"active"}">
<div class="top"><span class="ptag">${esc(j.platform)}</span><span class="u">${esc(j.url)}</span>
<span class="pct">${(j.percent||0).toFixed(0)}%</span></div>
<div class="bar"><div style="width:${j.percent||0}%"></div></div>
<div class="meta"><b class="st-${j.status}">${statusVi[j.status]||j.status}</b>
${j.speed?`<span>Tốc độ <b>${esc(j.speed)}</b></span>`:""}
${j.eta?`<span>Còn lại <b>${esc(j.eta)}</b></span>`:""}
${j.total?`<span>Dung lượng <b>${esc(j.total)}</b></span>`:""}
${j.stage?`<span>${esc(j.stage)}</span>`:""}
${j.files&&j.files.length?`<span>File: <b>${esc(j.files.join(", "))}</b></span>`:""}</div></div>`).join("");
const last=jobs[jobs.length-1];if(last&&last.log)$("log").textContent=last.log;
const active=jobs.some(j=>!j.done);
if(wasActive&&!active&&jobs.length){const j=jobs[jobs.length-1];
toast(j.status==="done"?"Tải xong ✓ Xem ở tab Kết quả đã tải":"Tải lỗi, xem nhật ký bên dưới")}
wasActive=active;
if(active)setTimeout(poll,700)}
async function loadLib(){await saveCfg();
const items=await(await fetch("/api/library?out="+encodeURIComponent($("out").value))).json();
$("libInfo").textContent=items.length+" file · "+$("out").value;
$("grid").innerHTML=items.map((it,i)=>`<div class="vcard">
<div class="thumb" onclick="play(${i})">${it.is_video
?`<img loading="lazy" src="/api/thumb?out=${encodeURIComponent($("out").value)}&path=${encodeURIComponent(it.path)}" onerror="this.outerHTML='<div class=audioic>🎬</div>'">`
:'<div class="audioic">🎵</div>'}<div class="play"><span>▶</span></div></div>
<div class="vbody"><div class="vname" title="${esc(it.name)}">${esc(it.name)}</div>
<div class="vmeta">${esc(it.size_human)} · ${esc(it.date)}${it.quality?" · "+esc(it.quality):""}</div>
<div class="vacts"><button class="btn" onclick="play(${i})">▶ Xem</button>
${it.url?`<button class="ghost" onclick="redl(${i})">Tải lại</button>`:""}
<button class="ghost danger" onclick="del(${i})">Xoá</button></div></div></div>`).join("")
||'<div class="empty"><div class="big">🎬</div>Chưa có video nào.<br>Dán link ở tab Tải video để bắt đầu.</div>';
window._items=items}
function play(i){const it=window._items[i];
$("player").innerHTML=(it.is_video
?`<video controls autoplay src="/api/file?out=${encodeURIComponent($("out").value)}&path=${encodeURIComponent(it.path)}"></video>`
:`<audio controls autoplay style="width:100%" src="/api/file?out=${encodeURIComponent($("out").value)}&path=${encodeURIComponent(it.path)}"></audio>`)
+`<p>${esc(it.name)}</p>`;window.scrollTo({top:0,behavior:"smooth"})}
function redl(i){const it=window._items[i];go(it.url,it.quality,it.format)}
async function del(i){const it=window._items[i];if(!confirm("Xoá "+it.name+"?"))return;
await fetch("/api/delete",{method:"POST",headers:{"Content-Type":"application/json"},
body:JSON.stringify({out:$("out").value,path:it.path})});toast("Đã xoá file");loadLib()}
init();poll();
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            return json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        except Exception:
            return {}

    def _serve_file(self, path: Path, download_name: str | None = None):
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            try:
                a, _, b = rng[6:].partition("-")
                start = int(a) if a else 0
                end = int(b) if b else size - 1
                end = min(end, size - 1)
            except ValueError:
                start, end = 0, size - 1
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download_name:
            self.send_header("Content-Disposition",
                             f"attachment; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        with path.open("rb") as f:
            f.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = f.read(min(1024 * 256, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        if parsed.path == "/":
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/api/config":
            self._json({"out": default_out()})
        elif parsed.path == "/api/jobs":
            with _LOCK:
                jobs = [dict(j) for j in JOBS.values()]
            self._json(jobs)
        elif parsed.path.startswith("/api/job/"):
            job = JOBS.get(parsed.path.rsplit("/", 1)[-1])
            self._json(job or {"log": "Không thấy job", "done": True, "status": "error"})
        elif parsed.path == "/api/library":
            out_dir = Path(qs.get("out", [default_out()])[0])
            self._json(list_library(out_dir))
        elif parsed.path in ("/api/file", "/api/thumb"):
            out_dir = Path(qs.get("out", [default_out()])[0])
            media = safe_media_path(qs.get("path", [""])[0], out_dir)
            if not media:
                return self._json({"error": "Không thấy file"}, 404)
            if parsed.path == "/api/thumb":
                thumb = make_thumbnail(media)
                if not thumb:
                    return self._json({"error": "Không tạo được ảnh bìa"}, 404)
                return self._serve_file(thumb)
            self._serve_file(media)
        else:
            self._json({"error": "404"}, 404)

    def do_POST(self):
        if self.path == "/api/config":
            data = self._body()
            out = (data.get("out") or "").strip()
            if out:
                cfg = load_config()
                cfg["out"] = out
                save_config(cfg)
                Path(out).mkdir(parents=True, exist_ok=True)
            return self._json({"out": default_out()})
        if self.path == "/api/browse-folder":
            chosen = browse_folder()
            if chosen:
                cfg = load_config()
                cfg["out"] = chosen
                save_config(cfg)
            return self._json({"path": chosen})
        if self.path == "/api/open-folder":
            data = self._body()
            return self._json({"ok": open_folder(Path(data.get("out") or default_out()))})
        if self.path == "/api/delete":
            data = self._body()
            media = safe_media_path(data.get("path", ""),
                                    Path(data.get("out") or default_out()))
            if not media:
                return self._json({"error": "Không thấy file"}, 404)
            media.unlink()
            thumb = media.parent / ".thumbs" / (media.stem + ".jpg")
            thumb.unlink(missing_ok=True)
            return self._json({"ok": True})
        if self.path != "/api/download":
            return self._json({"error": "404"}, 404)
        data = self._body()
        if not valid_url(data.get("url", "")):
            return self._json({"error": "Link không hợp lệ"}, 400)
        if data.get("quality") not in QUALITY_FORMATS:
            data["quality"] = "best"
        if data.get("out"):
            cfg = load_config()
            cfg["out"] = data["out"]
            save_config(cfg)
        job_id = uuid.uuid4().hex[:12]
        with _LOCK:
            JOBS[job_id] = {"id": job_id, "url": data["url"],
                            "platform": detect_platform(data["url"]),
                            "status": "queued", "percent": 0.0, "speed": "",
                            "eta": "", "total": "", "stage": "", "log": "",
                            "done": False, "files": []}
        JOB_QUEUE.put((job_id, data))
        self._json({"job": job_id, "queue_position": JOB_QUEUE.qsize()})


def serve(port: int = 8765) -> None:
    ensure_tools()
    print(f"Giao diện: http://127.0.0.1:{port}  (Ctrl+C để dừng)")
    webbrowser.open(f"http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    serve()
