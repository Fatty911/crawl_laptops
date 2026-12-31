"""Per-configuration evidence. Scheduling and display hints never grant admission."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

if __package__:
    from .evidence_checks import compare_reports, issue_kind, title_disagreements
    from .crawler_utils import ARC_BOARD, ARC_PROCESSOR, ambiguous_capacity, gpu_state, keyboard_states, specification_fields
else:
    from evidence_checks import compare_reports, issue_kind, title_disagreements
    from crawler_utils import ARC_BOARD, ARC_PROCESSOR, ambiguous_capacity, gpu_state, keyboard_states, specification_fields

KEYBOARD = ("numeric_keypad", "keyboard_backlight")
SUPPLEMENT = ("brightness", "hdr_brightness", "storage_protocol", "storage_slots", "screen_type",
              "color_gamut", "ports", "battery_wh", "weight_kg", "usb4", "usb_pd",
              "video_output", "port_bandwidth_gbps", "thunderbolt_version", "memory_expandable")
IDENTIFIERS = ("cpu", "gpu", "dedicated_gpu", "memory_gb", "storage_gb", "screen_size",
               "resolution", "refresh_rate")
HOST_SOURCE = {"item.jd.com": "JD", "detail.zol.com.cn": "ZOL",
               "product.pconline.com.cn": "PConline", "www.machenike.com": "Machinike"}


def coerce_bool(value):
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"true", "1", "yes", "y", "是", "有", "支持"}:
        return True
    if normalized in {"false", "0", "no", "n", "否", "无", "不支持"}:
        return False
    return None


_DISCRETE = re.compile(
    rf"{ARC_BOARD}|"
    r"(?:RTX|GTX|RX|MX)\s*(?:Pro\s*|A)?\d{3,4}(?!\d)"
    r"(?:[\s-]*(?:Ti(?:[\s-]*SUPER)?|SUPER|Max[\s-]?[QP]|XTX|XT|GRE|Ada|Blackwell|"
    r"M(?:[\s-]*XTX?)?|S|D)(?![a-z]))*", re.I)
_INTEGRATED = re.compile(
    rf"{ARC_PROCESSOR}|"
    r"(?<![a-z])(?:radeon\s*(?:\d{3,4}m|graphics|vega\s*\d+)|"
    r"iris\s*(?:xe|pro|plus|graphics)(?:\s*\d+)?|(?:intel\s*)?u?hd\s*graphics(?:\s*\d{3,4})?|"
    r"(?:intel\s*)?u?hd\s*\d{3,4}(?!\s*(?:[/x×*]|hz|p\b|nit|[a-z0-9]))|intel\s*(?:graphics|u?hd\b))", re.I)


def gpu_models(text, integrated=True):
    value = re.sub(r"\((?:TM|R)\)", "", str(text or ""), flags=re.I)
    for pattern in (_DISCRETE, _INTEGRATED) if integrated else (_DISCRETE,):
        for match in pattern.finditer(value):
            name = re.sub(r"[\s-]", "", match[0].upper())
            name = re.sub(r"^ARC(?:TM|™)", "ARC", name)
            yield re.sub(r"^(?:INTEL)?(U?HD)(?:GRAPHICS)?", r"\1", name)


def gpu_model(text, *, integrated=False):
    """Prefer the discrete identifier of a dual-GPU product for its native listing."""
    return next(gpu_models(text, integrated), None)


def gpu_readings(row):
    fields = (row.get("title"), row.get("gpu"), (row.get("evidence") or {}).get("gpu"))
    return {model for value in fields for model in gpu_models(value)}


def conflicting_models(models):
    # An explicit pair can have one of each. Differing signals about the same
    # component are never treated as two installed adapters.
    discrete = {name for name in models if _DISCRETE.fullmatch(name)}
    return len(discrete) > 1 or len(models - discrete) > 1


def gpu_signature(row):
    """Unknown text is not a missing value. Do not erase a variant by guessing."""
    value = str(row.get("gpu") or "").strip()
    if not value:
        return gpu_model(row.get("title"), integrated=True) or gpu_model((row.get("evidence") or {}).get("gpu"), integrated=True)
    return gpu_model(value, integrated=True) or ("raw:" + value.casefold())


def keyboard_status(row, field):
    """Retain explicit restrictions through re-merges even when the Boolean is null."""
    raw = (row.get("evidence") or {}).get(field)
    states = {keyboard_states(raw or "")[field], (row.get("keyboard_states") or {}).get(field)}
    values = [o.get("value") for o in row.get("field_evidence", {}).get(field, [])]
    for value in [row.get(field), *values]:
        if value is True:
            states.add("yes")
        elif value is False:
            states.add("no")
        elif value in ("conflict", "optional", "no", "yes"):
            states.add(value)
    known = states - {None, "unknown"}
    if "conflict" in known or len(known) > 1:
        return "conflict"
    return next(iter(known), "unknown")


def owner(url):
    try:
        loc = urlsplit(url or "")
        return HOST_SOURCE.get(loc.netloc) if loc.scheme == "https" else None
    except ValueError:
        return None


def time_key(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo:
            return stamp.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        pass
    return ""


def remember_offer(item, price, url, timestamp, source, *, archive=False):
    """One most recent observation per source, listing and type. Never redate a cached price."""
    if type(price) not in (int, float) or not 0 < price < 1_000_000:
        return False
    source = owner(url) or source
    kind = "historical" if archive or not time_key(timestamp) else (
        "retail" if source in {"JD", "Machinike"} else "reference")
    offer = dict(price=price, source=source, url=url, checked_at=timestamp, kind=kind)
    offers = item.setdefault("offers", [])
    for index, old in enumerate(offers):
        if (old["source"], old.get("url"), old["kind"]) == (source, url, kind):
            if time_key(old.get("checked_at")) >= time_key(timestamp):
                return False
            offers[index] = offer
            break
    else:
        offers.append(offer)
    if kind != "historical" and (not item.get("price") or time_key(timestamp) > time_key(item.get("price_checked_at"))):
        item.update(price=price, price_url=url, price_checked_at=timestamp)
    return True


def _remember_history(item, field, entry):
    """Keep up to three superseded dated readings per bound field and platform, outside current evidence."""
    source, url = entry.get("source"), entry.get("url")
    if (field not in IDENTIFIERS+KEYBOARD+SUPPLEMENT or not source or owner(url)!=source
            or item.get("source_urls",{}).get(source)!=url or not time_key(entry.get("checked_at"))):
        return
    history = item.setdefault("field_history", {}).setdefault(field, [])
    reading = {k:entry[k] for k in ("source","url","checked_at","value","raw") if k in entry}
    if reading in history:
        return
    group = [e for e in history if e["source"]==source] + [reading]
    group.sort(key=lambda e:time_key(e["checked_at"]), reverse=True)
    history[:] = [e for e in history if e["source"]!=source] + group[:3]


def remember_value(item, field, value, source, url, stamp, raw=None):
    if value in (None, "", []):
        return False
    entry = dict(source=source, value=value, url=url, checked_at=stamp)
    if raw and (raw != value or field in SUPPLEMENT):
        entry["raw"] = str(raw)[:500]
    facts = item.setdefault("field_evidence", {}).setdefault(field, [])
    # Compare a full platform/URL cohort, not the first observation alone.
    # Multiple values at the newest time are real evidence of disagreement.
    peers = [e for e in facts if (e["source"],e.get("url")) == (source,url)]
    incoming = time_key(stamp)
    newest = max((time_key(e.get("checked_at")) for e in peers),default="")
    if incoming < newest:
        _remember_history(item, field, entry)
        return False
    superseded = []
    for old in peers:
        when = time_key(old.get("checked_at"))
        if when == incoming:
            if old["value"] == value and (field != "gpu" or old.get("raw")==entry.get("raw")):
                return False
            if incoming or field in (*KEYBOARD, "dedicated_gpu", "gpu"):
                continue
            return False
        # Never let an ordinary refresh grant eligibility over a documented
        # restriction. Only the explicit, verified keyboard recheck may retire it.
        if field in KEYBOARD and old.get("value") is not True:
            continue
        if not when and field in ("gpu","dedicated_gpu") and old.get("value")!=value:
            continue
        superseded.append(old)
    for old in superseded:
        _remember_history(item, field, old)
        facts.remove(old)
    facts.append(entry)
    return True


def source_gpu_state(row):
    """Resolve one native listing before any neighboring evidence is folded into it."""
    readings = {row.get("dedicated_gpu_state"),
                gpu_state(row.get("title"), row.get("gpu"), (row.get("evidence") or {}).get("gpu"))}
    if row.get("gpu_conflict") or conflicting_models(gpu_readings(row)):
        return "conflict"
    flag = coerce_bool(row.get("dedicated_gpu"))
    if flag is not None:
        readings.add("yes" if flag else "no")
    readings.add({"integrated": "no", "dedicated": "yes"}.get(row.get("gpu_type")))
    known = readings - {"unknown", None, ""}
    return "conflict" if len(known) > 1 else next(iter(known), "unknown")


def observe_gpu(item, row, source):
    status = source_gpu_state(row)
    value = {"yes": True, "no": False}.get(status, status)
    raw = (row.get("evidence") or {}).get("gpu") or row.get("gpu") or row.get("title")
    for reading in (row.get("title"), row.get("gpu"), (row.get("evidence") or {}).get("gpu")):
        for model in gpu_models(reading):
            remember_value(item, "gpu", model, source, row.get("source_url"),
                           row.get("fetched_at"), reading)
    if status == "unknown" and not raw:
        return False
    return remember_value(item, "dedicated_gpu", value, source, row.get("source_url"),
                          row.get("fetched_at"), raw)


def add_observation(item, row, source):
    """Caller has already bound the native detail page to a unique compatible SKU."""
    url = row.get("source_url")
    stamp = row.get("fetched_at")
    changed = remember_offer(item, row.get("price"), row.get("price_url") or url,
                             row.get("price_checked_at") or stamp, source)
    changed = observe_gpu(item, row, source) or changed
    raw = row.get("evidence") or {}
    if (not item.get("gpu") and row.get("gpu") and row.get("dedicated_gpu") is False
            and item.get("dedicated_gpu") is False and gpu_state(row["gpu"]) == "no"):
        item["gpu"] = row["gpu"]
    for key in IDENTIFIERS + KEYBOARD + SUPPLEMENT:
        if key == "dedicated_gpu" or (key == "gpu" and gpu_model(row.get("gpu"), integrated=True)):
            continue
        value = row.get(key)
        if key in KEYBOARD:
            status = keyboard_status(row, key)
            if status in ("optional", "conflict"):
                value = status
            elif raw.get(key + "_fact_url") or not raw.get(key):
                continue
        detail = raw.get(key)
        if key in ("usb4", "usb_pd", "thunderbolt_version", "video_output", "port_bandwidth_gbps"):
            detail = raw.get("ports") or row.get("ports")
        if remember_value(item, key, value, source, url, stamp, detail):
            if key in SUPPLEMENT and item.get(key) in (None, "", []):
                item[key] = value
            changed = True
    resolve_reports(item)
    return changed


def comparable(key, value):
    """Only remove display aliases. Model numbers, Ti, HX and other variants survive."""
    if key not in ("cpu", "gpu"):
        return value
    if key == "gpu":
        model = gpu_model(value, integrated=True)
        if model:
            return model
    text = str(value or "").strip().lower()
    text = re.sub(r"^(?:nvidia\s+|amd\s+|intel\s+|英特尔\s*|酷睿\s*|geforce\s+|core\s+)+", "", text)
    text = re.sub(r"^(?:ryzen|锐龙)\s*(?=[3579])", "r", text)
    return re.sub(r"[\s-]", "", text)


def _gpu_kind(reports, direct):
    # Two source badges do not locate the disagreement: compare each
    # provider's own readings first, excluding pooled legacy evidence.
    models, flags = {}, {}
    for entry in reports.get("gpu", []):
        source = direct(entry)
        if source:
            group = models.setdefault(source, set())
            group.update(gpu_models(entry.get("value")))
            group.update(gpu_models(entry.get("raw")))
    for entry in reports.get("dedicated_gpu", []):
        source = direct(entry)
        if source:
            value = entry.get("value")
            if value in ("conflict", "optional"):
                return "within_source"
            flag = coerce_bool(value)
            if flag is not None:
                flags.setdefault(source, set()).add(flag)
    if any(map(conflicting_models, models.values())) or any(len(v) > 1 for v in flags.values()):
        return "within_source"
    if conflicting_models(set().union(*models.values())) or len(set().union(*flags.values())) > 1:
        return "cross_source"
    entries = [*reports.get("gpu", []), *reports.get("dedicated_gpu", [])]
    return "historical" if any(e.get("source") == "历史合并记录" for e in entries) else "uncertain"


def resolve_reports(item):
    reports = item.get("field_evidence", {})
    conflicts, kinds, notes = {}, {}, {}

    def direct(entry):
        source = entry.get("source")
        url = entry.get("url")
        if (source and source == owner(url) and time_key(entry.get("checked_at"))
                and item.get("source_urls", {}).get(source) == url):
            return source
        return None

    if item.get("configuration_ambiguous"):
        conflicts["configuration"] = "多种硬件配置均可能匹配，仅保留本商品的证据"
        kinds["configuration"] = "uncertain"
    for key in (*SUPPLEMENT, *KEYBOARD, *IDENTIFIERS):
        if key in ("ports", "gpu", "dedicated_gpu") or len(reports.get(key, [])) < 2:
            continue
        kind, note = compare_reports(key, reports[key], direct)
        if note:
            notes[key] = note
        if kind:
            kinds[key] = kind
            conflicts[key] = {
                "cross_source": "不同商品来源的参数读数不一致",
                "within_source": "同一商品来源的参数读数不一致",
                "historical": "历史合并值与其他读数不一致，需重查原始参数",
                "uncertain": "读数不一致，来源归属待核",
            }[kind]
    for key in ("memory_gb", "storage_gb"):
        if any(ambiguous_capacity(e.get("raw")) for e in reports.get(key,[])):
            notes[key] = "字段包含容量范围或上限，不参与多源互证"
            conflicts.setdefault(key,notes[key])
            kinds.setdefault(key,"uncertain")
    for key, reason in title_disagreements(item).items():
        entries = reports.get(key, [])
        if key in conflicts:
            notes[key] = reason
            continue
        conflicts[key] = reason
        kinds[key] = issue_kind([e for e in entries if e.get("url") == item.get("source_url")], direct)
        if not (item.get("evidence") or {}).get(key):
            notes[key] = "参数原文不完整，需重查该商品详情"
    for field in KEYBOARD:
        status = keyboard_status(item, field)
        if status in {"conflict", "optional"}:
            conflicts[field] = "键盘证据冲突" if status == "conflict" else "仅有选配证据"
    models = gpu_readings(item)
    for report in reports.get("gpu", []):
        models.update(gpu_models(report["value"]))
        models.update(gpu_models(report.get("raw")))
    signature = gpu_signature(item)
    if signature and signature.startswith("raw:") and gpu_readings(item):
        conflicts["gpu"] = "显卡参数无法与具体独显型号对应"
    if conflicting_models(models):
        conflicts["gpu"] = "显卡具体型号或版本不同，需核对商品配置"
    flag = coerce_bool(item.get("dedicated_gpu"))
    states = {source_gpu_state(item)}
    for report in reports.get("dedicated_gpu", []):
        value = report["value"]
        states.add({True: "yes", False: "no"}.get(coerce_bool(value), value if value in ("conflict", "optional") else "unknown"))
    states.discard("unknown")
    if "gpu" in conflicts or "conflict" in states or len(states) > 1:
        conflicts["dedicated_gpu"] = "标题或显卡参数冲突，暂不按确定的显卡配置筛选"
        state = "conflict"
    else:
        state = next(iter(states), "unknown")
    if state in {"conflict", "optional"}:
        item.update(dedicated_gpu=None, gpu_type="unknown")
    elif state in {"yes", "no"}:
        flag = state == "yes"
        item.update(dedicated_gpu=flag, gpu_type="dedicated" if flag else "integrated")
    else:
        item.update(dedicated_gpu=None, gpu_type="unknown")
    item["dedicated_gpu_state"] = state
    item["gpu_conflict"] = state == "conflict"
    if "dedicated_gpu" in conflicts:
        kind = _gpu_kind(reports, direct)
        kinds["dedicated_gpu"] = kind
        if "gpu" in conflicts:
            kinds["gpu"] = kind
        if kind == "historical":
            notes["gpu"] = "历史合并证据可能混入同系列配置，需重查各商品详情"
    for key in conflicts:
        if key not in kinds:
            kinds[key] = issue_kind(reports.get(key, []), direct)
    item["conflicts"] = conflicts
    item["conflict_kinds"] = kinds
    item["comparison_notes"] = notes
    # Only in the corroboration check: restored, independently dated ZOL
    # observations fill gaps, never supersede current evidence or settle a conflict.
    archive = item.get("archive_evidence") or {}
    restored = archive.get("readings", {})
    # Two badges do not prove agreement. Require two independent listings
    # that each observed the same four identifying components.
    verified = set(item.get("atomic_source_names", []))
    required = ["cpu", "memory_gb", "storage_gb", "dedicated_gpu"]
    if flag is True:
        required.append("gpu")
    for key in required:
        readings = reports.get(key, [])
        saved = restored.get(key)
        if (saved and saved.get("source")=="ZOL" and saved.get("url")==item.get("source_url")
                and saved.get("checked_at")==archive.get("checked_at")==item.get("fetched_at")
                and not any(e.get("source")=="ZOL" for e in readings)):
            readings = [*readings, saved]
        verified &= {e["source"] for e in readings
                     if time_key(e.get("checked_at")) and owner(e.get("url")) == e["source"]
                     and item.get("source_urls", {}).get(e["source"]) == e["url"]
                     and (key not in ("memory_gb", "storage_gb") or not ambiguous_capacity(e.get("raw")))
                     and comparable(key, e["value"]) == comparable(key, item.get(key))}
    item["core_sources"] = sorted(verified)
    item["multi_verified"] = len(verified) > 1 and not conflicts


def collect_reports(item, rows):
    """Keep original attribution when the input is itself an already merged row."""
    item["field_evidence"] = {}
    item["offers"] = []
    item.pop("field_history", None)
    item.pop("archive_evidence", None)
    for row in rows:
        for field, entries in row.get("field_history", {}).items():
            for entry in entries:
                _remember_history(item, field, entry)
        for offer in row.get("offers", []):
            remember_offer(item, offer["price"], offer.get("url"), offer.get("checked_at"),
                           offer["source"], archive=offer["kind"] == "historical")
        for field, facts in row.get("field_evidence", {}).items():
            for entry in facts:
                remember_value(item, field, entry["value"], entry["source"], entry.get("url"),
                               entry.get("checked_at"), entry.get("raw"))
        url = row.get("source_url")
        sources = row.get("atomic_source_names", [])
        source = sources[0] if len(sources) == 1 else owner(url)
        if not row.get("field_evidence"):
            # A legacy merged value cannot be credited to every linked provider.
            label = source if len(sources) == 1 else "历史合并记录"
            add_observation(item, row, label or row.get("source", "历史记录"))
        else:
            if not row["field_evidence"].get("dedicated_gpu"):
                observe_gpu(item, row, source if len(sources) == 1 else "历史合并记录")
            remember_offer(item, row.get("price"), row.get("price_url") or url,
                           row.get("price_checked_at"), source or "历史记录")
    raw = item.get("evidence") or {}
    for field in KEYBOARD:
        if raw.get(field + "_fact_url"):
            remember_value(item, field, item[field], "品牌官网", raw[field + "_fact_url"],
                           raw.get(field + "_checked_at"), raw[field + "_fact"])
    resolve_reports(item)


def enrich_item(item):
    for key, val in specification_fields({"ports": item.get("ports") or []}).items():
        if key in SUPPLEMENT and val is not None and item.get(key) in (None, "", []):
            item[key] = val
            for report in item.get("field_evidence", {}).get("ports", []):
                if specification_fields({"ports": report["value"]}).get(key) == val:
                    remember_value(item, key, val, report["source"], report.get("url"),
                                   report.get("checked_at"), report["value"])
    for source, fact in item.get("listing_evidence", {}).items():
        remember_offer(item, fact.get("price"), fact.get("detail_url") or fact.get("url"),
                       fact.get("checked_at"), source)
    if item.get("historical_price"):
        remember_offer(item, item["historical_price"], item.get("source_urls", {}).get("ZOL"),
                       "2026-08", "ZOL", archive=True)
    resolve_reports(item)
