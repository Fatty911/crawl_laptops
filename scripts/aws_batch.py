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
PC_SERIES_LIMIT, PC_SIBLING_LIMIT = 6, 16
PC_CATALOG_PAGES, PC_CATALOG_SERIES, PC_CATALOG_DETAILS = 8, 6, 12
ASSET = "rankings.json"
SITES = ("nbs.jiucai.eu.org", "nbs2.jiucai.eu.org", "nbs3.jiucai.eu.org")
BEIJING = timezone(timedelta(hours=8))
GAP_START = (8, 25)
INCREMENT_START = (10, 30)
GAP_DAYS = ("20261213", "20261214", "20261215", "20261217", "20261218", "20261219", "20261220")
BRIDGE_DAYS = ("20261227", "20261228", "20261229")
ENCODING = dict(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def gap_slot(day):
    """Keep frozen campaigns replayable. Allow three daytime passes after each increment."""
    if day in GAP_DAYS:
        return GAP_DAYS.index(day)
    if day in BRIDGE_DAYS:
        return len(GAP_DAYS) + BRIDGE_DAYS.index(day)
    if not isinstance(day, str) or not re.fullmatch(r"[0-9]{8}", day):
        return None
    try:
        date = datetime.strptime(day, "%Y%m%d")
    except ValueError:
        return None
    if date.year < 2027 or date.day not in (2, 3, 4, 17, 18, 19):
        return None
    # Keep rotating the focus pages even across a new month or year.
    return (len(GAP_DAYS) + len(BRIDGE_DAYS) + (date.year - 2027) * 72
            + (date.month - 1) * 6 + (date.day - 2 if date.day < 16 else date.day - 14))


def period(now):
    """Most recent scheduled start, including catch-up after downtime."""
    day = now.astimezone(BEIJING) - timedelta(hours=INCREMENT_START[0], minutes=INCREMENT_START[1])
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
        if "catalog_proof" in row or "series_proof" in row:
            raise ValueError("unranked observation has a rank")
        key = row.get("source_product_id")
        if (not isinstance(key, str) or not key.strip() or key in seen
                or row.get("source") != source or row.get("atomic_source_names") != [source]
                or not row.get("title") or not valid_link(source, row.get("source_url", ""))
                or type(row.get("source_rank")) is not int or row["source_rank"] < 1
                or "source_urls" in row or "source_ranks" in row):
            raise ValueError(f"{source}: invalid source evidence or duplicate ID")
        seen.add(key)


def series_members(rows):
    """Validate rankless siblings separately. Neither estimates nor padding count as observations."""
    from scripts.pc_series import valid_proof, valid_catalog
    known = {r["source_product_id"] for r in rows}
    variants = []
    for parent in rows:
        children = parent.get("pc_siblings", [])
        if not isinstance(children, list) or len(children) + len(variants) > PC_SIBLING_LIMIT:
            raise ValueError("invalid series detail budget")
        for child in children:
            if (parent.get("gap_target") is not True or parent.get("crawl_warning") or parent.get("cache_fallback")
                    or not valid_proof(child) or "pc_siblings" in child
                    or child["source_product_id"] in known
                    or child["series_proof"]["url"] != parent.get("series_url")
                    or child.get("series_url") != parent.get("series_url")
                    or parent.get("spec_url") != parent["source_url"][:-5]+"_detail.html"
                    or not re.fullmatch(r"[1-9][0-9]{0,19}", parent["source_product_id"])
                    or parent["source_url"] != child["source_url"].rsplit("/", 1)[0] + "/" + parent["source_product_id"] + ".html"):
                raise ValueError("invalid series detail or duplicate product")
            known.add(child["source_product_id"])
            variants.append(child)
    catalogs = [r for r in rows if "pc_catalog" in r]
    if catalogs:
        children = catalogs[0]["pc_catalog"]
        if (len(catalogs)!=1 or not isinstance(children,list) or not 1<=len(children)<=PC_CATALOG_DETAILS
                or len(rows)<MIN_ROWS):
            raise ValueError("invalid catalogue detail budget")
        pages, via_series = {}, {}
        for child in children:
            if not valid_catalog(child) or child["source_product_id"] in known:
                raise ValueError("invalid catalogue proof or duplicate product")
            proof = child["catalog_proof"]
            if "series_proof" in child:
                url = child["series_url"]
                if via_series.setdefault(url, child["series_proof"]["sha256"]) != child["series_proof"]["sha256"]:
                    raise ValueError("inconsistent catalogue series")
            if pages.setdefault(proof["url"],proof["sha256"]) != proof["sha256"]:
                raise ValueError("inconsistent catalogue page")
            known.add(child["source_product_id"])
            variants.append(child)
        if len(pages)>PC_CATALOG_PAGES or len(via_series)>PC_CATALOG_SERIES:
            raise ValueError("excessive catalogue pages")
    if len(variants) + len(rows) > MAX_ROWS:
        raise ValueError("series observations exceed the PConline batch budget")
    return variants


def check_catalog_times(variants, started, cycle, now):
    for row in variants:
        if "catalog_proof" not in row:
            continue
        card = datetime.fromisoformat(row["catalog_proof"]["checked_at"])
        observed = datetime.fromisoformat(row.get("fetched_at") or "")
        series = datetime.fromisoformat(row["catalog_proof"]["series_at"]) if "series_proof" in row else card
        if (not card.tzinfo or not observed.tzinfo or not series.tzinfo or not started<=card<=series<=observed<=now
                or observed.astimezone(BEIJING).strftime("%Y%m%d")!=cycle):
            raise ValueError("stale catalogue observation")


def check_batch(data, expected, cycle, commit):
    if len(data) > MAX_BYTES or digest(data) != expected:
        raise ValueError("raw batch size or digest mismatch")
    batch = json.loads(data)
    started = datetime.fromisoformat(batch["started"])
    if started.tzinfo is None:
        raise ValueError("missing batch timezone")
    if batch.get("kind") == "gap":
        local = started.astimezone(BEIJING)
        if (gap_slot(cycle) is None or cycle != local.strftime("%Y%m%d")
                or not GAP_START <= (local.hour, local.minute) < (15, 31)
                or not re.fullmatch("[a-f0-9]{64}", batch.get("baseline_sha256", ""))):
            raise ValueError("invalid daily gap window or baseline")
    elif batch.get("kind", "increment") != "increment" or period(started) != cycle:
        raise ValueError("unexpected increment period")
    if (batch.get("schema") != 1 or not re.fullmatch(r"[0-9a-f]{40}", commit)
            or batch.get("commit") != commit or batch.get("period") != cycle):
        raise ValueError("unexpected batch period or producer")
    sources, failed = batch["sources"], batch["failed"]
    if (not sources or not isinstance(sources, dict) or not isinstance(failed, dict)
            or set(sources) & set(failed) or set(sources) | set(failed) != set(HOSTS)):
        raise ValueError("missing source accounting")
    for source, rows in sources.items():
        check_rows(source, rows)
        if any("pc_siblings" in r or "pc_catalog" in r for r in rows):
            if source != "PConline" or batch.get("kind") != "gap":
                raise ValueError("series observations require a PConline gap batch")
            check_catalog_times(series_members(rows), started, cycle, datetime.now(timezone.utc))
            parents = [r for r in rows if r.get("pc_siblings")]
            if len({r["series_url"] for r in parents}) > PC_SERIES_LIMIT:
                raise ValueError("too many PConline series")
            for parent in parents:
                seed_time = datetime.fromisoformat(parent.get("fetched_at") or "")
                if not seed_time.tzinfo or seed_time < started:
                    raise ValueError("stale series parent")
                for row in parent["pc_siblings"]:
                    observed = datetime.fromisoformat(row.get("fetched_at") or "")
                    if (not observed.tzinfo or observed < seed_time
                            or observed.astimezone(BEIJING).strftime("%Y%m%d") != cycle):
                        raise ValueError("stale series observation")
        if batch.get("kind") == "gap" and len(rows) > MAX_ROWS:
            raise ValueError("gap source exceeds daily budget")
    for source, proof in batch.get("carried", {}).items():
        if (source not in sources or not re.fullmatch("[a-f0-9]{40}", proof["commit"])
                or proof["sha256"] != digest(json.dumps(sources[source], **ENCODING).encode())):
            raise ValueError("invalid earlier source capture")
    return batch


def tag(cycle, sha):
    return f"aws-raw-{cycle}-{sha[:16]}"


def lineage(batch, sha):
    return {
        **({"kind": "gap", "baselineSha256": batch["baseline_sha256"]}
           if batch.get("kind") == "gap" else {}),
        "period": batch["period"], "producer": batch["commit"], "sha256": sha,
        "counts": {s: len(rows) for s, rows in batch["sources"].items()},
        "sourceCommits": {s: batch.get("carried", {}).get(s, {}).get("commit", batch["commit"])
                          for s in batch["sources"]},
        "failed": sorted(batch["failed"]),
    }
