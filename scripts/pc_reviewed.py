"""Scope manual PConline evidence to an exact, independently checked listing."""
import json
import re
from functools import lru_cache
from pathlib import Path

if __package__:
    from .catalog_quality import gpu_model, time_key
    from .crawler_utils import parse_capacity_gb
else:
    from catalog_quality import gpu_model, time_key
    from crawler_utils import parse_capacity_gb


FACTS = Path(__file__).resolve().parents[1] / "config/pconline_details.json"
PRODUCT = re.compile(r"https://product\.pconline\.com\.cn/notebook/[\w-]+/([1-9]\d*)\.html", re.ASCII)


@lru_cache(maxsize=1)
def observations():
    # A collector-only installation does not process or publish the catalogue.
    if not FACTS.exists():
        return {}
    result = {}
    for fact in json.loads(FACTS.read_bytes()):
        url, specs = fact["url"], fact["specs"]
        if (not PRODUCT.fullmatch(url) or url in result
                or not re.fullmatch("[0-9a-f]{64}", fact["detail_sha256"])
                or not time_key(fact["checked_at"]) or not specs.get("型号别称")
                or not fact["title"].endswith(specs["型号别称"])
                or not all(specs.get(k) for k in ("处理器", "显卡类型", "内存容量", "硬盘容量",
                                                  "屏幕尺寸", "屏幕分辨率", "屏幕刷新率"))
                or (fact["price"] is not None and (type(fact["price"]) not in (int, float)
                                                    or not 0 < fact["price"] < 1_000_000))):
            raise ValueError("invalid PConline observation")
        result[url] = fact
    return result


def detach_disproved_link(item):
    """Keep the native ZOL SKU, removing only a proven, misassigned secondary URL."""
    links = item.get("source_urls") or {}
    url = links.get("PConline")
    if not url or not links.get("ZOL") or item.get("source_url") != links["ZOL"]:
        return False
    fact = observations().get(url)
    pair = fact and fact.get("disputed_pair")
    if (not pair or not re.fullmatch(r"https://detail\.zol\.com\.cn/notebook/index\d+\.shtml", links["ZOL"])
            or set(pair) != {"source_url", "title", "gpu", "storage_gb"}
            or any(item.get(key) != value for key, value in pair.items())):
        return False
    gpu = gpu_model(fact["specs"]["显卡芯片"])
    disk = parse_capacity_gb(fact["specs"]["硬盘容量"])
    if (not disk or not gpu or not gpu_model(item["gpu"]) or not item["storage_gb"]
            or gpu == gpu_model(item["gpu"]) or disk == item["storage_gb"]
            or gpu_model(fact["title"]) != gpu or gpu_model(pair["title"]) != gpu_model(pair["gpu"])):
        raise ValueError("reviewed link lacks two independent hardware disagreements")
    # Do not touch the admitting observations or infer a replacement link.
    links.pop("PConline")
    sources = sorted(set(item["atomic_source_names"]) - {"PConline"})
    item.update(source="+".join(sources), atomic_source_names=sources, source_count=len(sources))
    for field in ("source_ranks", "listing_evidence"):
        item.get(field, {}).pop("PConline", None)
    if "source_ranks" in item:
        item["source_rank"] = min(item["source_ranks"].values(), default=None)
    if "keyboard_unverified_sources" in item:
        item["keyboard_unverified_sources"] = [s for s in item["keyboard_unverified_sources"] if s != "PConline"]
    for name, evidence in item.get("field_evidence", {}).items():
        item["field_evidence"][name] = [e for e in evidence if e.get("source") != "PConline" and e.get("url") != url]
    detail = url[:-5] + "_detail.html"
    item["offers"] = [r for r in item.get("offers", [])
                      if r.get("source") != "PConline" and r.get("url") not in (url, detail)]
    if item.get("price_url") in (url, detail):
        item.update(price=None, price_url=None, price_checked_at=None)
    item["pc_link_exclusion"] = {"checked_at": fact["checked_at"], "detail_sha256": fact["detail_sha256"],
                                 "reason": "显卡和硬盘容量均不符"}
    return True
