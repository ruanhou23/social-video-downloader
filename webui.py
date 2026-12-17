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

PAGE = """<!doctype html><html lang="vi"><meta charset="utf-8">
<title>Tải Video Mạng Xã Hội</title>
<style>body{font-family:system-ui;max-width:900px;margin:24px auto;padding:0 16px;background:#111;color:#eee}
input,select,button{font-size:15px;padding:10px;border-radius:8px;border:1px solid #444;background:#1c1c1c;color:#eee}
#url{width:100%;box-sizing:border-box} .row{display:flex;gap:8px;margin:10px 0;flex-wrap:wrap;align-items:center}
button{background:#0a7;color:#fff;border:0;cursor:pointer} button.ghost{background:#333}
pre{background:#000;padding:12px;border-radius:8px;height:180px;overflow:auto;white-space:pre-wrap}
.bar{height:18px;background:#333;border-radius:9px;overflow:hidden;margin:6px 0}
.bar>div{height:100%;background:linear-gradient(90deg,#0a7,#3cf);width:0;transition:width .4s}
.job{background:#1a1a1a;padding:12px;border-radius:10px;margin:8px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}
.card{background:#1a1a1a;border-radius:10px;padding:10px} .card img{width:100%;border-radius:6px;aspect-ratio:16/9;object-fit:cover;background:#000}
.card .name{font-size:13px;word-break:break-all;margin:6px 0} .meta{font-size:12px;color:#aaa}
.tabs button{background:#333} .tabs button.on{background:#0a7} video{width:100%;max-height:70vh;background:#000}
label{font-size:14px}</style>
<h2>Tải Video Mạng Xã Hội</h2>
<p>YouTube · TikTok · Facebook · Instagram · X · Threads · Reddit · Vimeo · Dailymotion · Twitch · Bilibili</p>
<div class="tabs row"><button id="tabDl" class="on" onclick="show('dl')">Tải video</button>
<button id="tabLib" onclick="show('lib')">Kết quả đã tải</button></div>
<section id="dl">
<input id="url" placeholder="Dán link video vào đây...">
<div class="row"><label>Nơi lưu:</label><input id="out" style="flex:1" title="Thư mục lưu">
<button class="ghost" onclick="browse()">📁 Chọn thư mục</button>
<button class="ghost" onclick="openFolder()">Mở thư mục</button></div>
<div class="row">
<select id="quality"><option value="best">Chất lượng tốt nhất</option><option value="1080">1080p</option>
<option value="720">720p</option><option value="480">480p</option><option value="360">360p</option>
<option value="audio">Chỉ tiếng</option></select>
<select id="format"><option value="mp4">MP4</option><option value="mp3">MP3</option></select>
<label><input type="checkbox" id="playlist"> Cả playlist</label>
<label><input type="checkbox" id="subs"> Phụ đề</label>
<select id="cookies"><option value="">Không cookie</option><option>chrome</option><option>edge</option>
<option>firefox</option><option>brave</option></select>
<button onclick="go()">Tải</button></div>
<div id="jobs"></div><pre id="log">Chỉ tải nội dung của chính bạn, nội dung được cấp phép hoặc nền tảng cho phép tải.</pre>
</section>
<section id="lib" style="display:none">
<div class="row"><button onclick="loadLib()">↻ Làm mới</button>
<button class="ghost" onclick="openFolder()">Mở thư mục lưu</button><span id="libInfo" class="meta"></span></div>
<div id="player"></div><div class="grid" id="grid"></div>
</section>
<script>
const $=id=>document.getElementById(id);
function show(t){$('dl').style.display=t=='dl'?'':'none';$('lib').style.display=t=='lib'?'':'none';
$('tabDl').className=t=='dl'?'on':'';$('tabLib').className=t=='lib'?'on':'';if(t=='lib')loadLib()}
async function init(){const c=await(await fetch('/api/config')).json();$('out').value=c.out}
async function browse(){const r=await(await fetch('/api/browse-folder',{method:'POST'})).json();
if(r.path){$('out').value=r.path;saveCfg()}else alert('Không mở được hộp chọn thư mục, hãy dán đường dẫn vào ô Nơi lưu.')}
async function saveCfg(){await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({out:$('out').value})})}
async function openFolder(){await saveCfg();await fetch('/api/open-folder',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify({out:$('out').value})})}
async function go(urlOverride,qOverride,fOverride){await saveCfg();
const body={url:urlOverride||$('url').value,quality:qOverride||$('quality').value,
format:fOverride||$('format').value,out:$('out').value,playlist:$('playlist').checked,
subs:$('subs').checked,cookies:$('cookies').value||null};
const r=await fetch('/api/download',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify(body)});const j=await r.json();
if(j.error)alert(j.error);else{show('dl');poll()}}
const statusVi={queued:'Đang chờ trong hàng đợi',downloading:'Đang tải',done:'Xong',error:'Lỗi'};
async function poll(){const jobs=await(await fetch('/api/jobs')).json();
$('jobs').innerHTML=jobs.map(j=>`<div class="job"><div>${j.platform} — ${j.url}</div>
<div class="bar"><div style="width:${j.percent||0}%"></div></div>
<div class="meta">${statusVi[j.status]||j.status} · ${(j.percent||0).toFixed(1)}%
${j.speed?'· '+j.speed:''} ${j.eta?'· còn '+j.eta:''} ${j.total?'· '+j.total:''} ${j.stage||''}</div></div>`).join('');
const last=jobs[jobs.length-1];if(last)$('log').textContent=last.log||'';
if(jobs.some(j=>!j.done))setTimeout(poll,700)}
async function loadLib(){await saveCfg();
const items=await(await fetch('/api/library?out='+encodeURIComponent($('out').value))).json();
$('libInfo').textContent=items.length+' file trong '+$('out').value;
$('grid').innerHTML=items.map((it,i)=>`<div class="card">
${it.is_video?`<img src="/api/thumb?out=${encodeURIComponent($('out').value)}&path=${encodeURIComponent(it.path)}" onerror="this.style.display='none'">`:'<div style="font-size:48px;text-align:center">🎵</div>'}
<div class="name">${it.name}</div><div class="meta">${it.size_human} · ${it.date}</div>
<div class="row"><button onclick="play(${i})">▶ Xem</button>
${it.url?`<button class="ghost" onclick="redl(${i})">Tải lại</button>`:''}
<button class="ghost" onclick="del(${i})">Xoá</button></div></div>`).join('')||'<p>Chưa có video nào.</p>';
window._items=items}
function play(i){const it=window._items[i];
$('player').innerHTML=it.is_video?`<video controls autoplay src="/api/file?out=${encodeURIComponent($('out').value)}&path=${encodeURIComponent(it.path)}"></video><p>${it.name}</p>`
:`<audio controls autoplay style="width:100%" src="/api/file?out=${encodeURIComponent($('out').value)}&path=${encodeURIComponent(it.path)}"></audio><p>${it.name}</p>`;
window.scrollTo(0,0)}
function redl(i){const it=window._items[i];go(it.url,it.quality,it.format)}
async function del(i){const it=window._items[i];if(!confirm('Xoá '+it.name+'?'))return;
await fetch('/api/delete',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify({out:$('out').value,path:it.path})});loadLib()}
init();poll();
</script></html>"""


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
