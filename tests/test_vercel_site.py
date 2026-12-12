import hashlib
import io
import json
from pathlib import Path
import zipfile

import pytest
from scripts.prepare_pages_payload import enrich_display
from vercel.api import site

ROOT = Path(__file__).resolve().parents[1]


def test_site_archive_only_serves_verified_data(monkeypatch):
    def archive(data):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for file in site.FILES:
                content = data
                if file == "data/manifest.json":
                    content = json.dumps({"latestSha256": hashlib.sha256(b"good").hexdigest()}).encode()
                z.writestr(file, content)
            z.writestr("private.txt", b"never")
        buf.seek(0)
        return buf
    monkeypatch.setattr(site, "cache", {})
    monkeypatch.setattr(site, "expires", 0)
    monkeypatch.setattr(site.urllib.request, "urlopen", lambda *a, **kw: archive(b"bad"))
    with pytest.raises(ValueError):
        site.assets()
    monkeypatch.setattr(site.urllib.request, "urlopen", lambda *a, **kw: archive(b"good"))
    assert "private.txt" not in site.assets()
    assert site.assets()["data/latest.json"] == b"good"


def test_archived_quote_requires_same_listing_and_title():
    row = next(r for r in map(json.loads, (ROOT / "crawl_state/zol/items.jsonl").read_bytes().splitlines())
               if r.get("price") and r["price"] > 0)
    base = dict(title=row["title"], source_urls={"ZOL": row["source_url"]},
                atomic_source_names=["ZOL"], price=None)
    items = [base, dict(base, title="another"), dict(base, price=1234)]
    enrich_display({"items": items})
    assert base["historical_price"] == row["price"] and base["price"] is None
    assert all("historical_price" not in r for r in items[1:])


def test_site_contract():
    workflow = (ROOT / ".cnb.yml").read_text(encoding="utf8")
    assert "CODEBERG_TOKEN" not in workflow
    assert "targets = SITES" in workflow
    app = (ROOT / "docs/app.js").read_text(encoding="utf8")
    assert all(k in app for k in ("数据爬取时间", "数据处理时间", "前端格式变化时间", "Asia/Shanghai"))
    assert "Number(item.price)" not in app
