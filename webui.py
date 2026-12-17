#!/usr/bin/env python3
"""Giao diện web local: dán link -> tải. Chạy: python downloader.py --web"""
from __future__ import annotations

import json
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from downloader import QUALITY_FORMATS, build_command, detect_platform, ensure_tools, valid_url

JOBS: dict[str, dict] = {}

PAGE = """<!doctype html><html lang="vi"><meta charset="utf-8">
<title>Tải Video Mạng Xã Hội</title>
<style>body{font-family:system-ui;max-width:760px;margin:32px auto;padding:0 16px;background:#111;color:#eee}
input,select,button{font-size:16px;padding:10px;border-radius:8px;border:1px solid #444;background:#1c1c1c;color:#eee}
#url{width:100%;box-sizing:border-box} .row{display:flex;gap:8px;margin:10px 0;flex-wrap:wrap}
button{background:#0a7;color:#fff;border:0;cursor:pointer} pre{background:#000;padding:12px;border-radius:8px;
height:300px;overflow:auto;white-space:pre-wrap} label{font-size:14px}</style>
<h2>Tải Video Mạng Xã Hội</h2>
<p>YouTube · TikTok · Facebook · Instagram · X · Threads · Reddit · Vimeo · Dailymotion · Twitch · Bilibili</p>
<input id="url" placeholder="Dán link video vào đây...">
<div class="row">
<select id="quality"><option value="best">Chất lượng tốt nhất</option><option value="1080">1080p</option>
<option value="720">720p</option><option value="480">480p</option><option value="360">360p</option>
<option value="audio">Chỉ tiếng</option></select>
<select id="format"><option value="mp4">MP4</option><option value="mp3">MP3</option></select>
<input id="out" value="downloads" title="Thư mục lưu">
<label><input type="checkbox" id="playlist"> Cả playlist</label>
<label><input type="checkbox" id="subs"> Phụ đề</label>
<select id="cookies"><option value="">Không cookie</option><option>chrome</option><option>edge</option>
<option>firefox</option><option>brave</option></select>
<button onclick="go()">Tải</button></div>
<pre id="log">Chỉ tải nội dung của chính bạn, nội dung được cấp phép hoặc nền tảng cho phép tải.</pre>
<script>
async function go(){const body={url:url.value,quality:quality.value,format:format.value,out:out.value,
playlist:playlist.checked,subs:subs.checked,cookies:cookies.value||null};
const r=await fetch('/api/download',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify(body)});const j=await r.json();log.textContent=j.error||'Đang tải...';
if(j.job){const t=setInterval(async()=>{const s=await(await fetch('/api/job/'+j.job)).json();
log.textContent=s.log;log.scrollTop=log.scrollHeight;if(s.done)clearInterval(t)},700)}}
</script></html>"""


def run_job(job_id: str, data: dict) -> None:
    import subprocess
    job = JOBS[job_id]
    out_dir = Path(data.get("out") or "downloads")
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = build_command(data["url"], out_dir, quality=data.get("quality", "best"),
                        fmt=data.get("format", "mp4"), playlist=bool(data.get("playlist")),
                        subtitles=bool(data.get("subs")),
                        cookies_browser=data.get("cookies"))
    job["log"] = f"[{detect_platform(data['url'])}] {data['url']}\n"
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    assert proc.stdout
    for line in proc.stdout:
        job["log"] = (job["log"] + line)[-8000:]
    rc = proc.wait()
    job["log"] += f"\n{'XONG' if rc == 0 else 'LỖI'} — lưu tại {out_dir}/"
    job["done"] = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # im lặng
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/api/job/"):
            job = JOBS.get(self.path.rsplit("/", 1)[-1])
            self._json(job or {"log": "Không thấy job", "done": True})
        else:
            self._json({"error": "404"}, 404)

    def do_POST(self):
        if self.path != "/api/download":
            return self._json({"error": "404"}, 404)
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not valid_url(data.get("url", "")):
            return self._json({"error": "Link không hợp lệ"}, 400)
        if data.get("quality") not in QUALITY_FORMATS:
            data["quality"] = "best"
        job_id = uuid.uuid4().hex[:12]
        JOBS[job_id] = {"log": "", "done": False}
        threading.Thread(target=run_job, args=(job_id, data), daemon=True).start()
        self._json({"job": job_id})


def serve(port: int = 8765) -> None:
    ensure_tools()
    print(f"Giao diện: http://127.0.0.1:{port}  (Ctrl+C để dừng)")
    webbrowser.open(f"http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    serve()
