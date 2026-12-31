"""Check merged records against the immutable pre-migration ZOL snapshot."""
from __future__ import annotations

from functools import lru_cache
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

if __package__:
    from .catalog_quality import KEYBOARD, gpu_model, observe_gpu, owner, remember_value, time_key
    from .crawler_utils import keyboard_states, normalize_resolution, gpu_state, parse_capacity_gb, title_capacities
    from .catalog_quality import source_gpu_state, resolve_reports
    from .evidence_checks import cpu_claim, title_disagreements
else:
    from catalog_quality import KEYBOARD, gpu_model, observe_gpu, owner, remember_value, time_key
    from crawler_utils import keyboard_states, normalize_resolution, gpu_state, parse_capacity_gb, title_capacities
    from catalog_quality import source_gpu_state, resolve_reports
    from evidence_checks import cpu_claim, title_disagreements

HISTORY = "7ceb6f143046129193aa9af5dc3be6802ba47044"
HISTORY_SHA = "4cbffa80f39797bcd594c9ce111dda427b608662c11b3320674f59feca8752dc"
ARCHIVE_PATH = "crawl_state/zol/enriched.jsonl"
SNAPSHOT_ENV = "LAPTOP_ZOL_CHECKPOINT"


def native(record):
    key = record.get("source_product_id")
    return (isinstance(key, str) and re.fullmatch(r"[1-9][0-9]{0,18}", key)
            and record.get("source_url") == f"https://detail.zol.com.cn/notebook/index{key}.shtml"
            and record.get("spec_url") == f"https://detail.zol.com.cn/{(int(key)+999)//1000}/{key}/param.shtml"
            and record.get("fetched_at") and not record.get("crawl_warning") and not record.get("cache_fallback"))


def index_snapshot(raw):
    if hashlib.sha256(raw).hexdigest() != HISTORY_SHA:
        raise ValueError("historical ZOL catalogue digest mismatch")
    valid = {}
    for row in map(json.loads, raw.splitlines()):
        if row.get("source") == "ZOL" and native(row):
            url = row["source_url"]
            if url in valid:
                raise ValueError("non-unique ZOL observation")
            valid[url] = row
    return valid


@lru_cache(maxsize=2)
def historical_index(path):
    if path:
        return index_snapshot(Path(path).read_bytes())
    # No network in the matcher. A CI checkout without history can be given
    # the independently pinned file by the processing step.
    try:
        proc = subprocess.run(["git", "show", HISTORY+":"+ARCHIVE_PATH],
                              env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
                              cwd=Path(__file__).resolve().parents[1], timeout=15,
                              capture_output=True)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {}
    return index_snapshot(proc.stdout) if not proc.returncode else {}


def checkpoint():
    return historical_index(os.environ.get(SNAPSHOT_ENV))


def independent_keyboard(item, obs, field):
    """A linked URL alone does not prove which SKU supplied the keyboard."""
    name, url = obs.get("source"), obs.get("url")
    stamp = time_key(obs.get("checked_at"))
    if (not stamp or datetime.fromisoformat(stamp) > datetime.now(timezone.utc)
            or not name or name != owner(url) or name not in item.get("atomic_source_names", ())
            or item.get("source_urls", {}).get(name) != url or obs.get("value") is not True
            or keyboard_states(obs.get("raw") or "")[field] != "yes"):
        return False
    if name == "ZOL":
        return url == item["source_url"] and stamp > time_key(item.get("fetched_at"))
    # Secondary reports must also have a dated native listing with the
    # exact same product URL. Never trust a positive from a legacy aggregate.
    listing = item.get("listing_evidence", {}).get(name, {})
    if (not listing.get("title") or listing.get("source_url") != url
            or stamp != time_key(listing.get("fetched_at"))
            or name in item.get("keyboard_unverified_sources", ())):
        return False
    if __package__:
        from .catalog_evidence import exact_variant
        from .crawl_pconline import title_fields, infer_brand
    else:
        from catalog_evidence import exact_variant
        from crawl_pconline import title_fields, infer_brand
    title = listing["title"]
    return exact_variant(dict(title_fields(title), source=name, title=title, brand=infer_brand(title)), item)


def _unmatched_keyboard(item, original):
    """Never use an orphan or a changed listing to justify its predecessor."""
    url = item.get("source_url")
    if owner(url) != "ZOL":
        return []
    stamp = time_key(item.get("fetched_at"))
    # A new observation must stand on its own. A same-time record with
    # altered identity is not a new observation.
    bound = (native(item) and item.get("source_urls",{}).get("ZOL") == url
             and stamp and datetime.fromisoformat(stamp) <= datetime.now(timezone.utc)
             and (not original or stamp > time_key(original.get("fetched_at"))))
    evidence = item.get("evidence") or {}
    for field in KEYBOARD:
        if item.get(field) is not True:
            continue
        reports = item.get("field_evidence",{}).get(field, [])
        own = bound and any(
            e.get("source") in ("ZOL","历史合并记录") and e.get("url")==url
            and e.get("value") is True and time_key(e.get("checked_at")) == stamp
            and e.get("raw") == evidence.get(field)
            and keyboard_states(e.get("raw") or "")[field]=="yes" for e in reports)
        if own:
            continue
        witnesses = [e for e in reports if independent_keyboard(item,e,field)]
        if witnesses:
            evidence[field] = witnesses[0]["raw"]
            item["evidence"] = evidence
        elif not bound or reports or item.get("checkpoint")==HISTORY:
            # An unbound assertion can no longer qualify this product.
            item[field] = None
    return []


def restore_core(item, index):
    """Restore missing ZOL readings after admission, from the pinned native row only.

    Some old parsers retained structured capacities but no memory/disk cell
    text. In that case require *both* explicit units in the independent ZOL
    listing and label them as title evidence, never as raw spec-table cells.
    """
    url = item.get("source_url")
    row = index.get(url)
    sources = item.get("atomic_source_names") or []
    if (not row or not native(row) or not native(item) or "ZOL" not in sources
            or row.get("source") != "ZOL" or row.get("atomic_source_names") != ["ZOL"]
            or not item.get("brand") or not isinstance(row.get("brand"), str)
            or (row["brand"] != item["brand"] and not (
                row["brand"].startswith(item["brand"]) and (row.get("title") or "").startswith(row["brand"])))
            or len(set(sources)) < 2 or item.get("source_urls", {}).get("ZOL") != url
            or item.get("configuration_ambiguous") or item.get("gpu_conflict")
            or item.get("conflicts") or title_disagreements(row) or title_disagreements(item)
            or any(not row.get(k) or row[k] != item.get(k) for k in (
                "source_product_id", "spec_url", "title", "fetched_at", "screen_size", "refresh_rate",
                "memory_gb", "storage_gb"))
            or not row.get("resolution") or normalize_resolution(row["resolution"]) != normalize_resolution(item.get("resolution"))):
        return
    stamp = time_key(row["fetched_at"])
    if not stamp or datetime.fromisoformat(stamp) > datetime.now(timezone.utc):
        return
    raw = row.get("evidence") or {}
    cpu = cpu_claim(raw.get("cpu"))
    if (not cpu or cpu != cpu_claim(row["title"]) or cpu != cpu_claim(item.get("cpu"))
            or raw["cpu"] == row["title"] or cpu[2] or re.search(r"可选|选配|[/或]",raw["cpu"])
            or not (cpu_claim(row.get("cpu")) == cpu or str(row.get("cpu")).lower() == cpu[1])):
        return
    flag = row.get("dedicated_gpu")
    if (type(flag) is not bool or item.get("dedicated_gpu") is not flag
            or not raw.get("gpu") or raw["gpu"] == row["title"]
            or source_gpu_state(row) != ("yes" if flag else "no")
            or gpu_state(raw["gpu"]) != ("yes" if flag else "no")):
        return
    model = gpu_model(raw["gpu"])
    if flag and (not model or any(gpu_model(v) != model for v in (row["title"], row.get("gpu"), item.get("gpu")))):
        return
    if not flag and gpu_model(row.get("gpu"), integrated=True) != gpu_model(item.get("gpu"), integrated=True):
        return
    keys = ("memory_gb", "storage_gb")
    if title_capacities(row["title"]) != tuple(row[k] for k in keys):
        return
    tokens = re.findall(r"(?<![\d.])\d+\s*[GT]B?(?![A-Za-z0-9])",row["title"],re.I)
    if len(tokens)!=2:
        return
    values = {"cpu": (item["cpu"], raw["cpu"]), "dedicated_gpu": (flag,raw["gpu"])}
    if flag:
        values["gpu"] = model,raw["gpu"]
    for field,token in zip(keys,tokens):
        cell = raw.get(field)
        if parse_capacity_gb(cell or token) != row[field] or parse_capacity_gb(token) != row[field]:
            return
        values[field] = row[field], cell or ("商品标题标注 " + token)
    # Corroboration only: archive readings never enter the current field,
    # GPU, conflict or price reducers. Recompute from the pinned snapshot.
    readings = {}
    for field,(value,original) in values.items():
        existing = item.get("field_evidence",{}).get(field,[])
        if not any(obs.get("source")=="ZOL" for obs in existing):
            readings[field] = dict(source="ZOL",url=url,checked_at=row["fetched_at"],value=value,raw=original)
    if readings:
        item["archive_evidence"] = dict(source="ZOL",sha256=HISTORY_SHA,checked_at=row["fetched_at"],
                                        readings=readings)
        resolve_reports(item)


def repair_observation(item, index, unclaimed):
    """Rebuild only the primary observation, never promote a neighbouring configuration."""
    url = item.get("source_url")
    original = index.get(url)
    if (not original or not native(item)
            or any(item.get(k) != original.get(k) for k in
                   ("title", "source_product_id", "fetched_at", "spec_url", "memory_gb", "storage_gb"))
            or normalize_resolution(item.get("resolution")) != normalize_resolution(original.get("resolution"))):
        return _unmatched_keyboard(item, original)
    if item.get("evidence") is None:
        item["evidence"] = {}
    if not isinstance(item["evidence"], dict):
        raise ValueError("invalid primary evidence")
    changes = []
    links = item.get("source_urls") or {}
    old = links.get("ZOL")
    reports = item.setdefault("field_evidence", {})
    if old != url:
        # Never reassign a price or link merely because a listing is similar.
        peer = index.get(old)
        if (peer and unclaimed and links == {"ZOL":old} and item.get("atomic_source_names") == ["ZOL"]
                and peer.get("resolution") and original.get("resolution")
                and normalize_resolution(peer["resolution"]) != normalize_resolution(original["resolution"])
                and not item.get("offers") and not item.get("price_url") and not item.get("price")
                and item.get("historical_price") is None and not item.get("price_checked_at")
                and not item.get("listing_evidence") and old not in str(reports)):
            links["ZOL"] = url
            item["source_rank"] = original["source_rank"]
            item["source_ranks"] = {"ZOL":original["source_rank"]}
            changes.append("source_url")
        # A blocked link migration must not skip the independent keyboard
        # check against this primary URL's exact archived observation.

    raw = original["evidence"]
    stamp = original["fetched_at"]
    def same_entry(obs):
        return (obs.get("source") in ("历史合并记录", "ZOL") and obs.get("url") == url
                and obs.get("checked_at") == stamp)

    for field in KEYBOARD:
        value = raw.get(field)
        if item.get(field) is not True:
            continue
        status = keyboard_states(value or "")[field]
        positive = original.get(field) is True and status == "yes"
        if positive and value == item["evidence"].get(field):
            continue
        # Rebuild from the actual primary observation regardless of whether
        # its link could move. An old positive never vouches for a different
        # URL. Retain explicit negatives, restrictions and independent proof.
        valid = [obs for obs in reports.get(field, []) if independent_keyboard(item, obs, field)]
        restrictions = [obs for obs in reports.get(field, []) if obs.get("value") is not True]
        superseded = [obs for obs in reports.get(field, []) if obs not in valid + restrictions]
        if superseded:
            item.setdefault("superseded_keyboard_reports", {})[field] = superseded
        reports[field] = valid + restrictions
        for suffix in ("_fact", "_fact_url", "_checked_at"):
            item["evidence"].pop(field+suffix, None)
        item.setdefault("keyboard_states", {})[field] = status
        item["evidence"][field] = value or ""
        item[field] = True if positive else None
        if positive:
            remember_value(item, field, True, "ZOL", url, stamp, value)
        elif status == "unknown" and valid and not restrictions:
            item[field] = True
            item["evidence"][field] = valid[0]["raw"]
            item["keyboard_states"][field] = "yes"
        changes.append(field)

    gpu = gpu_model(raw.get("gpu"))
    if (links.get("ZOL") == url and gpu and original.get("dedicated_gpu") is True
            and gpu == gpu_model(original.get("gpu")) == gpu_model(item.get("gpu")) == gpu_model(item["title"])
            and item.get("gpu_conflict") and gpu != gpu_model(item["evidence"].get("gpu"))
            and reports.get("gpu") and reports.get("dedicated_gpu")
            and all(same_entry(obs) and obs["source"] == "历史合并记录"
                    for key in ("gpu","dedicated_gpu") for obs in reports[key])):
        # A legacy aggregate is not an independent source or a new GPU reading.
        item["superseded_gpu_reports"] = {key: reports.pop(key) for key in ("gpu", "dedicated_gpu")}
        item["evidence"]["gpu"] = raw["gpu"]
        item.update(gpu_conflict=False, dedicated_gpu=True, dedicated_gpu_state="yes", gpu_type="dedicated")
        observe_gpu(item, original, "ZOL")
        changes.append("gpu")
    if changes:
        item["native_recheck"] = {"fields": changes, "sha256": HISTORY_SHA, "checked_at": stamp}
    return changes
