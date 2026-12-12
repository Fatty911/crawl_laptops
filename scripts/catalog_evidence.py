"""Attach reviewed listing facts to already admitted configurations only."""
import json
import re
from datetime import datetime
from pathlib import Path

try:
    from scripts.crawl_pconline import title_fields
    from scripts.crawler_utils import clean_catalog_fields, infer_brand
    from scripts.merge_data import build_identity_key, canonical_cpu_identity, compatible_sku
except ModuleNotFoundError:
    from crawl_pconline import title_fields
    from crawler_utils import clean_catalog_fields, infer_brand
    from merge_data import build_identity_key, canonical_cpu_identity, compatible_sku


def gpu_model(text):
    match = re.search(r"(?:RTX|GTX|RX)\s*\d{4}(?:M(?:\s*XT)?|\s*Ti)?\b", text or "", re.I)
    return re.sub(r"\s+", "", match[0]).upper() if match else None


def exact_variant(candidate, item):
    if build_identity_key(candidate) != build_identity_key(item) or not compatible_sku(candidate, item):
        return False
    if not re.fullmatch(r"(?:intel-(?:ultra|i)[3579]|amd-r[3579])-\d{3,5}h[xsk]?", canonical_cpu_identity(candidate)):
        return False
    if any(not candidate.get(k) or candidate[k] != item.get(k) for k in ("memory_gb", "storage_gb")):
        return False
    gpu = gpu_model(candidate["title"])
    if not gpu or gpu != gpu_model(item.get("gpu")):
        return False
    title_gpu = gpu_model(item["title"])
    return not title_gpu or title_gpu == gpu


def apply_listing_facts(payload, facts=None):
    """Never copy CPU or keyboard evidence, or make identity decisions from native IDs."""
    if facts is None:
        facts = json.loads((Path(__file__).resolve().parents[1] / "config/verified_listings.json").read_bytes())
    items = payload["items"]
    for item in items:
        clean_catalog_fields(item)
    for fact in facts:
        url, title = fact["url"], fact["title"]
        checked = datetime.fromisoformat(fact["checked_at"])
        price = fact["price"]
        if (not re.fullmatch(r"https://product\.pconline\.com\.cn/notebook/[\w-]+/\d+\.html", url)
                or not re.fullmatch("[0-9a-f]{64}", fact["detail_sha256"]) or checked.tzinfo is None
                or (price is not None and (type(price) not in (float, int) or not 0 < price < 1_000_000))):
            raise ValueError("invalid reviewed listing")
        linked = [i for i in items if i.get("source_urls", {}).get("PConline") == url]
        if linked:
            # Even the same page may change variants. Only fill an exact unchanged title.
            if len(linked) != 1 or linked[0]["title"] != title:
                continue
            item = linked[0]
        else:
            candidate = dict(title_fields(title), source="PConline", title=title, brand=infer_brand(title))
            matches = [i for i in items if exact_variant(candidate, i)]
            if len(matches) != 1 or "PConline" in matches[0]["atomic_source_names"]:
                continue
            item = matches[0]
            item.setdefault("source_urls", {})["PConline"] = url
            item["atomic_source_names"] = sorted(set(item["atomic_source_names"]) | {"PConline"})
            item["source_count"] = len(item["atomic_source_names"])
            item["source"] = "+".join(item["atomic_source_names"])
            unverified = item.get("keyboard_unverified_sources", [])
            item["keyboard_unverified_sources"] = sorted(set(unverified) | {"PConline"})
        detail = url.removesuffix(".html") + "_detail.html"
        item.setdefault("listing_evidence", {})["PConline"] = {**fact, "detail_url": detail}
        if price and not item.get("price"):
            item.update(price=price, price_url=detail, price_checked_at=checked.isoformat())
    if any("PConline" in i.get("listing_evidence", {}) for i in items):
        payload["sources"] = sorted(set(payload["sources"]) | {"PConline"})
