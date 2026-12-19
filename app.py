#!/usr/bin/env python3
"""Lightweight video download server for Ahmed's app.

POST /download {"url": "https://..."} -> merged MP4 (best video + best audio).
GET  /        -> app page (index.html).
GET  /health  -> health check JSON.
GET  /version -> page version JSON (update banner).
Stdlib only; extraction via yt-dlp, merging via ffmpeg (yt-dlp calls it).
For videos the user owns or has permission to download.
"""
import ipaddress
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PORT = int(os.environ.get("PORT", "7860"))  # HF Spaces default; Render sets PORT
VERSION = 3  # bump when index.html changes; page shows red update banner
INDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
MAX_SECONDS = int(os.environ.get("MAX_SECONDS", "600"))
RATE = {}  # ip -> [timestamps]
LOCK = threading.Lock()


def public_host(url: str) -> bool:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    try:
        infos = socket.getaddrinfo(p.hostname, None)
    except socket.gaierror:
        return False
    blocked = [ipaddress.ip_network(n) for n in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
        "127.0.0.0/8", "169.254.0.0/16", "::1/128", "fc00::/7", "fe80::/10",
    )]
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if any(ip in net for net in blocked):
            return False
    return True


def rate_ok(ip: str) -> bool:
    now = time.time()
    with LOCK:
        hits = [t for t in RATE.get(ip, []) if now - t < 3600]
        if len(hits) >= 30:
            RATE[ip] = hits
            return False
        hits.append(now)
        RATE[ip] = hits
        return True


def download(url: str, workdir: str) -> str:
    out = os.path.join(workdir, "video.%(ext)s")
    cmd = [
        "yt-dlp", "--no-playlist", "--no-warnings",
        # Prefer original H.264 (WhatsApp/iPhone friendly) at best quality,
        # else best video + best audio merged, else best single file.
        "-f", "bv*[vcodec^=avc1]+ba/b[vcodec^=avc1]/bv*+ba/b",
        "--merge-output-format", "mp4",
        "--max-filesize", "300M",
        "-o", out, url,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    files = [os.path.join(workdir, f) for f in os.listdir(workdir)]
    files = [f for f in files if os.path.getsize(f) > 0]
    if r.returncode != 0 or not files:
        tail = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(tail[-1] if tail else "download failed")
    path = max(files, key=os.path.getsize)
    # Transcoding VP9->H.264 is CPU-heavy; enable only on a strong host
    # (TRANSCODE=1). Free Render (0.1 CPU) should leave it off.
    if os.environ.get("TRANSCODE") == "1":
        path = ensure_h264(path, workdir)
    return path


def ensure_h264(path: str, workdir: str) -> str:
    """WhatsApp/iPhone dislike VP9-in-MP4; transcode video only, keep audio as-is."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name", "-of", "csv=p=0", path],
        capture_output=True, text=True, timeout=60)
    if probe.stdout.strip() == "h264":
        return path
    out = os.path.join(workdir, "video_h264.mp4")
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", path, "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy",
         "-movflags", "+faststart", out],
        capture_output=True, text=True, timeout=600)
    return out if r.returncode == 0 and os.path.getsize(out) > 0 else path


class Handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Expose-Headers", "Content-Disposition")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            try:
                with open(INDEX, "rb") as f:
                    body = f.read()
            except OSError:
                return self._json(500, {"ok": False, "error": "page missing"})
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
        elif path == "/health":
            self._json(200, {"ok": True, "service": "video-downloader"})
        elif path == "/version":
            self._json(200, {"ok": True, "version": VERSION})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path != "/download":
            return self._json(404, {"ok": False, "error": "not found"})
        if not rate_ok(self.client_address[0]):
            return self._json(429, {"ok": False, "error": "too many requests, try later"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length) or b"{}")
            url = str(data.get("url", "")).strip()
        except Exception:
            return self._json(400, {"ok": False, "error": "bad request"})
        if not re.match(r"https?://", url) or not public_host(url):
            return self._json(400, {"ok": False, "error": "invalid or blocked url"})
        try:
            with tempfile.TemporaryDirectory() as td:
                path = download(url, td)
                size = os.path.getsize(path)
                self.send_response(200)
                self._cors()
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", 'attachment; filename="video.mp4"')
                self.end_headers()
                with open(path, "rb") as f:
                    while chunk := f.read(1 << 20):
                        self.wfile.write(chunk)
        except subprocess.TimeoutExpired:
            self._json(504, {"ok": False, "error": "download timed out"})
        except Exception as e:
            self._json(502, {"ok": False, "error": str(e)[:300]})

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)


if __name__ == "__main__":
    print(f"listening on 0.0.0.0:{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
