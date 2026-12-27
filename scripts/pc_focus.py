"""PConline discovery hints. Only freshly fetched ranking rows can enter a batch."""

from collections import defaultdict
from datetime import datetime
import json
import re

from scripts.aws_batch import ASSET, MAX_BYTES, check_batch, gap_slot
from scripts.crawl_pconline import PAGE_SIZE, title_fields
from scripts.merge_data import canonical_cpu_identity, canonical_model_family, normalize_brand
from scripts.catalog_quality import gpu_model


def past_cards(directory, day):
    """Read at most 10 earlier accepted snapshots. Never take a price or proof from a hint."""
    if directory.name != day or directory.parent.name != "gaps":
        return []
    latest = {}
    folders = sorted((p for p in directory.parent.iterdir() if re.fullmatch("[0-9]{8}", p.name)
                      and p.name < day and gap_slot(p.name) is not None), reverse=True)
    today = datetime.strptime(day, "%Y%m%d")
    for folder in folders[:10]:
        if (today - datetime.strptime(folder.name, "%Y%m%d")).days > 45:
            break
        try:
            raw, receipt = folder / ASSET, folder / "receipt.json"
            if (folder.is_symlink() or raw.is_symlink() or receipt.is_symlink()
                    or raw.stat().st_size > MAX_BYTES or receipt.stat().st_size > 256 * 1024):
                continue
            state = json.loads(receipt.read_bytes())
            origin = state["origin"]
            if (state.get("phase") != "accepted" or state.get("period") != folder.name
                    or origin["period"] != folder.name or origin.get("kind") != "gap"):
                continue
            batch = check_batch(raw.read_bytes(), origin["sha256"], folder.name, origin["producer"])
            for row in batch["sources"].get("PConline", []):
                if 0 < row["source_rank"] <= 5000 and isinstance(row.get("title"), str):
                    latest.setdefault(row["source_product_id"], {
                        k: row.get(k) for k in ("source", "brand", "title", "source_url",
                                                "source_rank", "crawl_warning")})
        except (KeyError, TypeError, AttributeError, ValueError, OSError):
            # A damaged old batch is not a reason to skip the live rankings.
            continue
    return list(latest.values())


def family_hint(row):
    """Intentionally broad for scheduling only. Never use to attach a listing."""
    family = canonical_model_family(row)
    brand = normalize_brand(row.get("brand"), row.get("title", ""))
    family = family.removeprefix(brand.casefold())
    family = re.sub(r"20[12]\d(?:款)?|(?:\d{2}(?:\.\d+)?)英寸", "", family)
    return brand.casefold(), family


def missing_index(targets):
    focus = defaultdict(list)
    for item, level, _ in targets:
        if ("PConline" in item.get("atomic_source_names", ()) or not item.get("source_urls")
                or item.get("gpu_conflict") or item.get("configuration_ambiguous")):
            continue
        key = family_hint(item)
        if all(key):
            focus[key].append((level, item))
    return focus


def hint_priority(card, focus):
    matches = focus.get(family_hint(card), ())
    if not matches:
        return None
    title = card["title"]
    spec = title_fields(title)
    cpu = canonical_cpu_identity(spec)
    gpu = gpu_model(title)
    sizes = re.findall(r"(?<![\d.])(\d+)\s*(GB|TB)(?![a-z])", title, re.I)
    levels = []
    for level, item in matches:
        if re.search(r"\d{3,5}h[xsk]?$", cpu) and cpu != canonical_cpu_identity(item):
            continue
        if gpu and (item.get("dedicated_gpu") is False or gpu_model(item.get("gpu")) not in (None, gpu)):
            continue
        if len(sizes) == 2 and any(spec[k] and item.get(k) and spec[k] != item[k]
                                   for k in ("memory_gb", "storage_gb")):
            continue
        if item.get("refresh_rate") and any(int(n) != item["refresh_rate"]
                                            for n in re.findall(r"(\d+)\s*Hz", title, re.I)):
            continue
        levels.append(level)
    return min(levels, default=None)


def followup_pages(original, old, focus, slot):
    """Keep the regular rotation. Revisit useful pages and explore deeper ranks."""
    scores = {}
    for card in old:
        warning = card.get("crawl_warning")
        if warning not in {"detail_failed:ProxyError", "detail_failed:ConnectTimeout",
                           "detail_failed:ReadTimeout", "ranking_only"}:
            continue
        priority = hint_priority(card, focus)
        if priority is not None:
            page = (card["source_rank"] - 1) // PAGE_SIZE + 1
            score = (priority, warning == "ranking_only", page)
            scores[page] = min(scores.get(page, score), score)
    pages = list(original)
    if not focus:
        return pages
    pending = [page for page in sorted(scores, key=scores.get) if page not in pages]
    # Spread up to eight revisits across cycles without losing priority for the default results.
    fixed = [page for page in pending if scores[page][0] <= 1][:4]
    other = [page for page in pending if page not in fixed]
    offset = (slot * 5) % max(len(other), 1)
    pages.extend((fixed + other[offset:] + other[:offset])[:8])
    # The former 7 x 12 rotation never went past page 85.
    extra = [86 + (slot * 4 + i) % 84 for i in range(4)]
    return list(dict.fromkeys([*pages, *extra]))
