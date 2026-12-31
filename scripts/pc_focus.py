"""PConline discovery hints. Only freshly fetched ranking rows can enter a batch."""

from collections import Counter, defaultdict
from datetime import datetime
import json
import re

from scripts.aws_batch import ASSET, MAX_BYTES, check_batch, gap_slot
from scripts.crawl_pconline import PAGE_SIZE, title_fields
from scripts.merge_data import canonical_cpu_identity, canonical_model_family, normalize_brand, explicit_model_years, BRAND_ALIASES
from scripts.catalog_quality import gpu_model


def past_cards(directory, day):
    """Read at most 10 earlier accepted snapshots. Never take a price or proof from a hint."""
    if directory.name != day or directory.parent.name != "gaps" or not directory.parent.is_dir():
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
    brand = normalize_brand(row.get("brand"), row.get("title", ""))
    title = explicit_model_years(row.get("title"))
    sub = re.match(r"^(?:联想|Lenovo)\s*(ThinkBook|ThinkPad)(?=\s|\d)",title,re.I)
    if sub and brand in ("联想","ThinkBook","ThinkPad"):
        brand = "ThinkBook" if sub[1].lower()=="thinkbook" else "ThinkPad"
        title = brand + title[sub.end():]
    # Some listing feeds omit the opening bracket before CPU/RAM/storage.
    # This coarse projection is never substituted for the native title.
    if "/" in title and not re.search(r"[(（]",title):
        chip = _CHIP.search(title)
        if chip:
            title=title[:chip.start()].strip()
    for alias,canonical in BRAND_ALIASES.items():
        if canonical == brand and alias.isascii():
            title = re.sub("^"+re.escape(alias)+r"\s*\("+re.escape(brand)+r"\)",brand,title,flags=re.I)
    family = canonical_model_family(dict(row,title=title,model=title,brand=brand))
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


def _years(title):
    family = re.split(r"[（(]", explicit_model_years(title), maxsplit=1)[0]
    return set(re.findall(r"(?<!\d)20[12]\d(?!\d)", family))


_CHIP = re.compile(
    r"(?<![A-Za-z0-9])(?P<family>i|r|ryzen|锐龙|u|ultra\s*x?|core|酷睿)\s*(?P<tier>[3579])"
    r"[\s-]*(?P<model>\d{3,5}\s*(?:hx3d|hx|hs|hk|h|ul|up|u|y|p|v|g[147]|x3d|xt|ks|kf|k|f|g|x))"
    r"(?![A-Za-z0-9])", re.I)


def _chip(text):
    match = _CHIP.search(text or "")
    if match is None:
        return None
    family = match["family"].replace(" ", "").lower()
    family = {"锐龙": "r", "ryzen": "r", "u": "ultra", "酷睿": "core"}.get(family, family)
    return (family, match["tier"], re.sub(r"\s+", "", match["model"]).lower())


def hint_priority(card, focus):
    matches = focus.get(family_hint(card), ())
    if not matches:
        return None
    title = card["title"]
    spec = title_fields(title)
    cpu = canonical_cpu_identity(spec)
    chip = _chip(title)
    years = _years(title)
    gpu = gpu_model(title)
    sizes = re.findall(r"(?<![\d.])(\d+)\s*(GB|TB)(?![a-z])", title, re.I)
    levels = []
    for level, item in matches:
        target_years = _years(item.get("title"))
        if years and target_years and not years.intersection(target_years):
            continue
        if (re.search(r"骁龙|snapdragon", title, re.I)
                and not re.search(r"骁龙|snapdragon", item.get("cpu") or "", re.I)):
            continue
        other = _chip(item.get("cpu")) or _chip(item.get("title"))
        if (other and re.search(r"(?i)\bR[3579]\s+H\s+\d{3}\b", title) and other[0]!="r"):
            continue
        if ("2.5K" in title.upper() and re.search(r"\bFHD\b",item.get("title",""),re.I)
                and item.get("resolution") in ("1920×1080","1920×1200")):
            continue
        if chip and other:
            if chip != other:
                continue
        elif re.fullmatch(r"(?:intel-(?:i|ultra)|amd-r)[3579]-\d{3,5}[a-z0-9]+", cpu):
            if cpu != canonical_cpu_identity(item):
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


def series_priority(label, focus, missing):
    """Only a scheduling hint. A family name cannot grant a link."""
    def key(v):
        text = re.sub(r"[\s·_-]","",explicit_model_years(v).casefold()).removesuffix("系列")
        return re.sub(r"^联想(?=think(?:pad|book))","",text)
    prefix = key(label)
    if len(prefix)<3:
        return None
    candidates = []
    for family,targets in focus.items():
        for level,item in targets:
            name = key(re.split(r"[（(]",item["title"])[0])
            if not name.startswith(prefix):
                continue
            suffix = name[len(prefix):]
            if suffix and suffix[0].isdigit() and not re.match(r"20[12]\d",suffix):
                continue
            candidates.append((level,-missing[family[0]],int(bool(suffix)),-len(targets)))
    return min(candidates,default=None)


def _rotate(pages, slot, width):
    if not pages:
        return []
    start = (slot * width) % len(pages)
    return pages[start:] + pages[:start]


def series_seeds(selected, cards, focus, slot, *, limit=5):
    """Use spare ranking seats for finding series, never as a matching signal."""
    targets = [r for r in selected if r.get("gap_target")]
    spare = [r for r in selected if not r.get("gap_target")]
    active = {family_hint(r) for r in targets}
    choices = {}
    for row in sorted(cards, key=lambda r: r["source_rank"]):
        key = family_hint(row)
        if key in active or not focus.get(key) or not re.fullmatch(
                r"https://product\.pconline\.com\.cn/notebook/[a-z0-9_-]+/[1-9][0-9]*\.html", row.get("source_url") or ""):
            continue
        choices.setdefault(key, row)
    sizes = Counter(k[0] for k,targets in focus.items() for _ in targets)
    ordered = sorted(choices, key=lambda k: (min(p for p,_ in focus[k]), -sizes[k[0]], -len(focus[k])))
    # Keep urgent seeds ahead of rotation, without locking the entire window.
    urgent = [k for k in ordered if min(p for p,_ in focus[k])<=1]
    fixed = _rotate(urgent,slot,2)[:2]
    others = [k for k in ordered if k not in fixed]
    selected_keys = fixed + _rotate(others,slot,max(1,limit-len(fixed)))
    seeds = [dict(choices[k], gap_target=True, series_probe=True)
             for k in selected_keys[:min(limit,len(spare))]]
    used = {r["source_product_id"] for r in seeds}
    return (targets + seeds + [r for r in spare if r["source_product_id"] not in used])[:len(selected)]


def followup_pages(original, old, focus, slot, *, refresh=(), linked=()):
    """Keep the regular rotation. Revisit useful pages and explore deeper ranks."""
    scores = {}
    for card in old:
        if card.get("source_url") in linked:
            continue
        warning = card.get("crawl_warning")
        if warning not in {"detail_failed:ProxyError", "detail_failed:ConnectTimeout",
                           "detail_failed:ReadTimeout", "detail_failed:http_502",
                           "detail_failed:http_503", "detail_failed:http_504", "ranking_only"}:
            continue
        priority = hint_priority(card, focus)
        if priority is not None:
            page = (card["source_rank"] - 1) // PAGE_SIZE + 1
            score = (priority, warning == "ranking_only", page)
            scores[page] = min(scores.get(page, score), score)
    # The 13 normal pages always precede optional requests, including
    # when little time is left. Neither refresh nor deep pages displace them.
    pages = list(dict.fromkeys(original))
    deep = [86 + (slot * 4 + i) % 84 for i in range(4)] if focus else []
    reserved = set(pages + deep)
    missing = [p for p in sorted(scores, key=scores.get) if p not in reserved]
    urgent = [p for p in missing if scores[p][0] <= 1]
    remaining = [p for p in missing if scores[p][0] > 1]
    revisit = _rotate(urgent, slot, 2)[:2] + _rotate(remaining, slot, 3) + _rotate(urgent, slot, 2)[2:]
    stale = list(dict.fromkeys(p for _, p in sorted(refresh) if p not in reserved))
    stale = _rotate(stale, slot, 3)
    # Reserve up to five for discovery, three for refreshing existing
    # matches, then reuse unused capacity. An overlapping page costs one slot.
    optional = list(dict.fromkeys(revisit[:5] + stale[:3] + revisit[5:] + stale[3:]))
    return pages + optional[:8] + deep
