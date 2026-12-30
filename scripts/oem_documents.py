"""Bounded private official-page evidence. Only short field excerpts are published."""
from __future__ import annotations

import base64
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import gzip
import io
import json
import re

from bs4 import BeautifulSoup

from scripts.aws_batch import BEIJING, ENCODING, digest
from scripts.oem_evidence import SEEDS, allowed, adapter, apply_columns
from scripts import oem_catalogs

LIMIT = 24
PAGE_LIMIT = 3 << 20
BUNDLE_LIMIT = 6 << 20
BODY_LIMIT = 26 << 20


def page(url, raw):
    """Do not execute scripts or infer a model from a redirect or a prompt."""
    text = raw.decode("utf-8", "replace")
    if "\ufffd" in text[:2000] or not text.strip():
        return None
    soup = BeautifulSoup(text, "html.parser")
    if not soup.title or re.search(r"验证|访问受限|拦截|404|403|not found|access denied",
                                  soup.title.get_text(" ", strip=True), re.I):
        return None
    return soup


def packet(url, raw, stamp):
    return dict(url=url, sha256=digest(raw), checked_at=stamp, body=base64.b64encode(
        gzip.compress(raw, compresslevel=6, mtime=0)).decode("ascii"))


def unpack(data, period, producer, now=None):
    """Check every document against the same finite allowlist as the collector."""
    now = now or datetime.now(timezone.utc)
    if (not isinstance(data,dict) or data.get("schema") != 1 or data.get("period") != period
            or not re.fullmatch(r"[0-9]{8}",period) or data.get("producer") != producer
            or not re.fullmatch("[0-9a-f]{40}",producer)
            or len(json.dumps(data,**ENCODING).encode()) > BUNDLE_LIMIT
            or not isinstance(data.get("pages"),list) or len(data["pages"]) > LIMIT):
        raise ValueError("invalid manufacturer bundle")
    if "pc_supplement" in data:
        from scripts.pc_inspection import verify
        verify(data["pc_supplement"], period, now)
    seen = set()
    total = 0
    for record in data["pages"]:
        url = record["url"]
        if (not any(allowed(brand,url) for brand in SEEDS) or url in seen
                or set(record) != {"url","checked_at","sha256","body"}):
            raise ValueError("invalid manufacturer page or duplicate")
        seen.add(url)
        stamp = datetime.fromisoformat(record["checked_at"])
        if (not stamp.tzinfo or stamp.astimezone(BEIJING).strftime("%Y%m%d") != period
                or not timedelta(0) <= now - stamp <= timedelta(days=90)):
            raise ValueError("invalid manufacturer observation time")
        packed = base64.b64decode(record["body"], validate=True)
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as archive:
            raw = archive.read(PAGE_LIMIT+1)
        total += len(raw)
        if not 0 < len(raw) <= PAGE_LIMIT or total > BODY_LIMIT or digest(raw) != record["sha256"]:
            raise ValueError("manufacturer content size or hash mismatch")
        yield record, raw


def extract(data, period, producer, now=None):
    cols, honor, seen, counts = [], {}, {}, Counter()
    for record, raw in unpack(data, period, producer, now):
        url = record["url"]
        soup = page(url,raw)
        if soup is None:
            continue
        seen[url] = {"url":url, "checked_at":record["checked_at"], "sha256":record["sha256"]}
        for brand in SEEDS:
            if not allowed(brand,url):
                continue
            counts[brand] += 1
            if brand == "荣耀":
                honor[url] = soup
            else:
                for col in adapter(brand).columns(brand,url,soup):
                    cols.append(dict(col, brand=brand, **seen[url]))
    # A named colour on a spec page can be joined only via the matching
    # official group ID in the product catalogue AND a matching store SKU.
    directory = SEEDS["荣耀"][0]
    pairs = oem_catalogs.combine("荣耀",honor)
    joined = {url for url,_,_ in pairs}
    for url, shop, col in pairs:
        cols.append(dict(col,brand="荣耀", **seen[url], shop_url=shop, shop_sha256=seen[shop]["sha256"],
                         shop_checked_at=seen[shop]["checked_at"], directory_url=directory,
                         directory_sha256=seen[directory]["sha256"], directory_checked_at=seen[directory]["checked_at"]))
    for url, soup in honor.items():
        if url not in joined:
            for col in oem_catalogs.columns("荣耀",url,soup):
                cols.append(dict(col,brand="荣耀",**seen[url]))
    return cols, counts


def enrich(payload, bundle, period, producer):
    cols, counts = extract(bundle,period,producer)
    stats = apply_columns(payload,cols)
    report = dict(period=period, digest=digest(json.dumps(bundle,**ENCODING).encode()),
                  pages=len(bundle["pages"]), columns=len(cols), **stats)
    if "baseline" in bundle:
        report["source_release"] = bundle["baseline"]
    brands = defaultdict(list)
    for item in payload["items"]:
        brands[item["brand"]].append(item)
    report["brands"] = {brand:dict(candidates=len(rows), supported=brand in SEEDS, pages=counts[brand],
                                  columns=sum(c["brand"]==brand for c in cols),
                                  linked=sum(bool(i.get("manufacturer_evidence")) for i in rows),
                                  exact=sum(any(v.get("scope")=="sku" for v in
                                                i.get("manufacturer_evidence",{}).values()) for i in rows))
                        for brand,rows in brands.items()}
    for brand, metrics in report["brands"].items():
        outcomes = bundle.get("outcomes",{}).get(brand,{})
        metrics["attempted"] = sum(int(v) for k,v in outcomes.items()
                                  if k=="attempted" and type(v) is int and 0<=v<=LIMIT)
        metrics["reason"] = (
            "暂无官网适配" if not metrics["supported"] else
            "未读取有效页面" if not metrics["pages"] and metrics["attempted"] else
            "本轮未采集" if not metrics["pages"] else
            "未取得结构化配置" if not metrics["columns"] else
            "未匹配完整机型" if not metrics["linked"] else
            "仅有系列或条件参考" if not metrics["exact"] else "有具体配置核验")
    payload.setdefault("pipeline",{})["manufacturer"] = report
    print("official pages",report["pages"],"columns",len(cols),"matched",stats,flush=True)
    return report
