"""Serve the public, verified Release archive independently of both Pages hosts."""
from http.server import BaseHTTPRequestHandler
import hashlib
import io
import json
import time
import urllib.request
import zipfile
from urllib.parse import parse_qs, urlsplit

BASE = "https://github.com/Fatty911/crawl_laptops/releases/latest/download/"
FILES = {"index.html": "text/html", "style.css": "text/css", "app.js": "text/javascript",
         "data/latest.json": "application/json", "data/manifest.json": "application/json",
         "data/filter_conditions.json": "application/json"}
cache = {}
expires = 0


def assets():
    global cache, expires
    if time.monotonic() >= expires:
        with urllib.request.urlopen(BASE + "verified-site.zip", timeout=15) as response:
            data = response.read(8 << 20)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 24 << 20:
                raise ValueError("oversized archive")
            files = {k: archive.read(k) for k in FILES}
        manifest = json.loads(files["data/manifest.json"])
        if hashlib.sha256(files["data/latest.json"]).hexdigest() != manifest["latestSha256"]:
            raise ValueError("payload mismatch")
        cache = files
        expires = time.monotonic() + 45
    return cache


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        path = parse_qs(url.query).get("asset", [url.path.lstrip("/") or "index.html"])[0]
        if path not in FILES:
            return self.send_error(404)
        try:
            blob = assets()[path]
        except Exception:
            if not cache:
                return self.send_error(503)
            blob = cache[path]
        self.send_response(200)
        self.send_header("Content-Type", FILES[path] + "; charset=utf-8")
        self.send_header("Cache-Control", "public, max-age=0, s-maxage=45, stale-if-error=300")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(blob)

    do_HEAD = do_GET
