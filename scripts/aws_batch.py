"""The source snapshot contract shared by the AWS producer and CNB consumer."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

REPO = "Fatty911/crawl_laptops"
HOSTS = {"ZOL": "detail.zol.com.cn", "JD": "item.jd.com", "PConline": "product.pconline.com.cn"}
MIN_ROWS, MAX_ROWS, BACKFILL = 50, 120, 600
MAX_BYTES = 12 * 1024 * 1024
ASSET = "rankings.json"
SITES = ("nbs.jiucai.eu.org", "nbs2.jiucai.eu.org", "nbs3.jiucai.eu.org")
BEIJING = timezone(timedelta(hours=8))
ENCODING = dict(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def period(now):
    """Most recent scheduled start, including catch-up after downtime."""
    day = now.astimezone(BEIJING) - timedelta(hours=10, minutes=30)
    return day.replace(day=16 if day.day >= 16 else 1).strftime("%Y%m%d")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path: Path, value):
    data = json.dumps(value, **ENCODING)
    temporary = path.with_suffix(".tmp")
    with temporary.open("wb") as handle:
        handle.write(data.encode())
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def valid_link(source, url):
    link = urlsplit(url)
    return link.scheme in ("https", "http") and link.netloc == HOSTS[source] and bool(link.path)


def check_rows(source, rows, *, archive=False):
    maximum = MAX_ROWS + (BACKFILL if source == "ZOL" else 0)
    if archive and source == "ZOL":
        maximum = 2202
    if source not in HOSTS or not isinstance(rows, list) or not MIN_ROWS <= len(rows) <= maximum:
        raise ValueError(f"{source}: incomplete or oversized source")
    seen = set()
    for row in rows:
        key = row.get("source_product_id")
        if (not isinstance(key, str) or not key.strip() or key in seen
                or row.get("source") != source or row.get("atomic_source_names") != [source]
                or not row.get("title") or not valid_link(source, row.get("source_url", ""))
                or type(row.get("source_rank")) is not int or row["source_rank"] < 1
                or "source_urls" in row or "source_ranks" in row):
            raise ValueError(f"{source}: invalid source evidence or duplicate ID")
        seen.add(key)


def check_batch(data, expected, cycle, commit):
    if len(data) > MAX_BYTES or digest(data) != expected:
        raise ValueError("raw batch size or digest mismatch")
    batch = json.loads(data)
    if (batch.get("schema") != 1 or not re.fullmatch(r"[0-9a-f]{40}", commit)
            or batch.get("commit") != commit or batch.get("period") != cycle
            or not re.fullmatch(r"\d{6}(01|16)", cycle)
            or period(datetime.fromisoformat(batch["started"])) != cycle):
        raise ValueError("unexpected batch period or producer")
    sources, failed = batch["sources"], batch["failed"]
    if (not sources or not isinstance(sources, dict) or not isinstance(failed, dict)
            or set(sources) & set(failed) or set(sources) | set(failed) != set(HOSTS)):
        raise ValueError("missing source accounting")
    for source, rows in sources.items():
        check_rows(source, rows)
    for source, proof in batch.get("carried", {}).items():
        if (source not in sources or not re.fullmatch("[a-f0-9]{40}", proof["commit"])
                or proof["sha256"] != digest(json.dumps(sources[source], **ENCODING).encode())):
            raise ValueError("invalid earlier source capture")
    return batch


def tag(cycle, sha):
    return f"aws-raw-{cycle}-{sha[:16]}"


def lineage(batch, sha):
    return {
        "period": batch["period"], "producer": batch["commit"], "sha256": sha,
        "counts": {s: len(rows) for s, rows in batch["sources"].items()},
        "sourceCommits": {s: batch.get("carried", {}).get(s, {}).get("commit", batch["commit"])
                          for s in batch["sources"]},
        "failed": sorted(batch["failed"]),
    }
