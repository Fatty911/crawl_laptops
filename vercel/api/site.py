"""Serve the public, verified Release archive independently of both Pages hosts."""
from http.server import BaseHTTPRequestHandler
import hashlib
import io
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
import zipfile
from urllib.parse import parse_qs, urlsplit

BASE = "https://github.com/Fatty911/crawl_laptops/releases/latest/download/"
FILES = {"index.html": "text/html", "style.css": "text/css", "app.js": "text/javascript",
         "data/latest.json": "application/json", "data/manifest.json": "application/json",
         "data/filter_conditions.json": "application/json"}
cache = {}
expires = 0
MIRROR = "https://nbs2.jiucai.eu.org/"


def mirror_files():
    def fetch(name):
        request = urllib.request.Request(MIRROR + ("" if name == "index.html" else name),
                                         headers={"User-Agent": "crawl-laptops-site-mirror/1.0",
                                                  "Cache-Control": "no-cache"})
        with urllib.request.urlopen(request, timeout=8) as response:
            if not response.geturl().startswith(MIRROR):
                raise ValueError("unexpected mirror redirect")
            data = response.read((8 << 20) + 1)
            if len(data) > 8 << 20:
                raise ValueError("oversized mirror asset")
            return data
    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(zip(FILES, pool.map(fetch, FILES)))


def assets():
    global cache, expires
    if time.monotonic() >= expires:
        try:
            with urllib.request.urlopen(BASE + "verified-site.zip", timeout=10) as response:
                data = response.read(8 << 20)
        except OSError:
            files = mirror_files()
        else:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if sum(i.file_size for i in archive.infolist()) > 24 << 20:
                    raise ValueError("oversized archive")
                files = {k: archive.read(k) for k in FILES}
        manifest = json.loads(files["data/manifest.json"])
        if hashlib.sha256(files["data/latest.json"]).hexdigest() != manifest["latestSha256"]:
            raise ValueError("payload mismatch")
        if "assetHashes" in manifest and manifest["assetHashes"] != {
                k: hashlib.sha256(v).hexdigest() for k, v in files.items() if k != "data/manifest.json"}:
            raise ValueError("inconsistent mirror assets")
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
