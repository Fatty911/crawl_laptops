"""CNB-only, link-only enrichment of the verified laptop catalogue."""

from collections import Counter, defaultdict
from urllib.parse import urlsplit

from scripts.aws_batch import valid_link
from scripts.catalog_evidence import exact_variant, gpu_model
from scripts.crawler_utils import normalize_resolution
from scripts.merge_data import build_identity_key, canonical_cpu_identity, compatible_sku


def native_detail(source, row):
    """Prove that the product and detail URL refer to the same native item."""
    if row.get("gap_target") is not True or row.get("crawl_warning"):
        return False
    url, detail = row["source_url"], row.get("spec_url", "")
    key = row["source_product_id"]
    if not key.isdigit() or not valid_link(source, url) or not valid_link(source, detail):
        return False
    path, spec = urlsplit(url).path, urlsplit(detail).path
    if source == "PConline":
        return path.endswith(f"/{key}.html") and spec == path[:-5] + "_detail.html"
    if source == "ZOL":
        return path == f"/notebook/index{key}.shtml" and spec.endswith(f"/{key}/param.shtml")
    return source == "JD" and spec == path == f"/{key}.html"


def same_configuration(row, item):
    if not compatible_sku(row, item):
        return False
    if row.get("numeric_keypad") is False or row.get("keyboard_backlight") is False:
        return False
    if any(row.get(k) and item.get(k) and row[k] != item[k]
           for k in ("screen_size", "refresh_rate")):
        return False
    resolution = normalize_resolution(row.get("resolution"))
    if resolution and item.get("resolution") and resolution != normalize_resolution(item["resolution"]):
        return False
    if exact_variant(row, item):
        gpu = gpu_model(row.get("gpu"))
        return not gpu or gpu == gpu_model(item.get("gpu"))
    # Integrated configurations need an explicit integrated flag on both sides,
    # full CPU, memory, storage and matching physical screen and resolution.
    cpu = canonical_cpu_identity(row)
    return (row.get("dedicated_gpu") is False and item.get("dedicated_gpu") is False
            and not any(gpu_model(r.get(k)) for r in (row, item) for k in ("title", "gpu"))
            and bool(resolution and item.get("resolution"))
            and build_identity_key(row) == build_identity_key(item)
            and cpu == canonical_cpu_identity(item) and cpu.endswith(("h", "hx", "hs", "hk"))
            and sum(c.isdigit() for c in cpu) >= 3
            and all(row.get(k) and row[k] == item.get(k) for k in ("screen_size", "memory_gb", "storage_gb")))


def attach_links(payload, batch):
    items = payload["items"]
    by_identity = defaultdict(list)
    used = set()
    for item in items:
        by_identity[build_identity_key(item)].append(item)
        used.update(item.get("source_urls", {}).values())
    before = sum(len(i["atomic_source_names"]) >= 2 for i in items)
    additions = Counter()
    for source, rows in batch["sources"].items():
        candidates = defaultdict(list)
        for row in rows:
            if row["source_url"] in used or not native_detail(source, row):
                continue
            matches = [i for i in by_identity.get(build_identity_key(row), []) if same_configuration(row, i)]
            if len(matches) != 1 or source in matches[0]["atomic_source_names"]:
                continue
            candidates[id(matches[0])].append((matches[0], row))
        for group in candidates.values():
            if len(group) != 1:
                continue
            item, row = group[0]
            item.setdefault("source_urls", {})[source] = row["source_url"]
            item.setdefault("source_ranks", {})[source] = row["source_rank"]
            item.setdefault("listing_evidence", {})[source] = {
                k: row[k] for k in ("title", "source_product_id", "source_url", "spec_url", "fetched_at")}
            item["atomic_source_names"] = sorted(set(item["atomic_source_names"]) | {source})
            item["source_count"] = len(item["atomic_source_names"])
            item["source"] = "+".join(item["atomic_source_names"])
            if row.get("numeric_keypad") is not True or row.get("keyboard_backlight") is not True:
                item["keyboard_unverified_sources"] = sorted(
                    set(item.get("keyboard_unverified_sources", [])) | {source})
            additions[source] += 1
    payload["sources"] = sorted(set(payload["sources"]) | set(additions))
    after = sum(len(i["atomic_source_names"]) >= 2 for i in items)
    stats = {"period": batch["period"], "total": len(items), "multi_before": before,
             "multi_after": after, "added_links": dict(additions)}
    payload.setdefault("pipeline", {})["gap"] = stats
    return stats
