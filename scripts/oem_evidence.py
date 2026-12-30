"""Resolve manufacturer evidence by complete hardware columns, never by one disputed value."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import unicodedata

from scripts.catalog_quality import gpu_model, gpu_models, owner, time_key
from scripts.crawler_utils import normalize_resolution, parse_weight_kg, parse_battery_wh, extract_brightness
from scripts.evidence_checks import cpu_claim, title_disagreements
from scripts import oem_asus, oem_catalogs

SEEDS = {**oem_asus.SEEDS, **oem_catalogs.SEEDS}
FIELDS = {"weight_kg":"weight", "battery_wh":"battery", "brightness":"display"}
HARDWARE = {"cpu","memory_gb","storage_gb","gpu","dedicated_gpu","screen_size","resolution","refresh_rate"}
MAX_AGE = timedelta(days=90)


def adapter(brand):
    return oem_asus if brand in oem_asus.SEEDS else oem_catalogs


def allowed(brand, url):
    return isinstance(brand, str) and brand in SEEDS and adapter(brand).allowed(brand, url)


def _text(text):
    return unicodedata.normalize("NFKC", str(text or "").replace("™","").replace("®","")).strip()


def _family(text, brand):
    # Do not strip generation, CPU edition, Plus, Max or sub-brand.
    name = re.split(r"[(（]", _text(text))[0].casefold()
    return re.sub(r"[\s·]+", "", name).removeprefix(brand.casefold())


def _cpu(text):
    return cpu_claim(re.sub(r"处理器|processor", " ", _text(text), flags=re.I))


def _memory(text):
    values = set()
    for line in _text(text).splitlines():
        line = re.split(r"[,;]|最大|扩展|支持|插槽|上限", line, maxsplit=1)[0].strip()
        size = re.match(r"^(\d{1,3})\s*GB\b", line, re.I)
        if not size:
            continue
        if len(re.findall(r"\d+\s*GB", line, re.I)) != 1 or re.search(r"[/+]|选配|可选",line):
            return set()
        times = re.search(r"\s*[xX×*]\s*(\d+)\s*$", line)
        if times and int(times[1]) not in (1,2,4):
            return set()
        values.add(int(size[1])*(int(times[1]) if times else 1))
    return values


def _storage(text):
    return {int(n)*(1024 if unit.lower()=="tb" else 1)
            for n,unit in re.findall(r"(?<![\d.])(\d{1,5})\s*([TG]B)(?![A-Za-z])", _text(text), re.I)}


def _hardware(row):
    display = _text(row.get("display"))
    return {
        "cpu":{v for s in re.split(r"[,，;；\r\n/或]", row.get("cpu","")) if (v:=_cpu(s))},
        "gpu":set(gpu_models(_text(row.get("gpu")))),
        "screen_size":{float(v) for v in re.findall(r"(?<!\d)(\d{2}(?:\.\d+)?)\s*(?:英寸|吋)",display)},
        "refresh_rate":{float(v) for v in re.findall(r"(?<!\d)(\d{2,3})\s*Hz",display,re.I)},
        "resolution":{normalize_resolution(v) for v in re.findall(r"\d{3,5}\s*[x×X*]\s*\d{3,5}",display)},
        "memory_gb":_memory(row.get("memory")), "storage_gb":_storage(row.get("storage")),
    }


def _eligible(item):
    """Use the same identity constraints on first match and subsequent replays."""
    return (type(item.get("dedicated_gpu")) is bool
            and bool(gpu_model(item.get("gpu"))) == item["dedicated_gpu"]
            and bool(gpu_model(item.get("gpu"),integrated=True))
            and not item.get("configuration_ambiguous") and not item.get("gpu_conflict")
            and not HARDWARE.intersection(item.get("conflicts",{}))
            and not title_disagreements(item))


def _level(item, col, spec):
    brand = item["brand"]
    family = _family(item["title"],brand)
    names = {_family(name,brand) for name in col["family"].split("/")}
    if not family or family not in names:
        return None
    if col.get("variant") and col["variant"] not in item["title"] and (col.get("shop_url") or not col.get("family_only")):
        return None
    if not _eligible(item):
        return None
    expected = {k:item.get(k) for k in spec}
    expected["gpu"] = gpu_model(item.get("gpu"), integrated=True)
    expected["cpu"] = _cpu(item.get("title")) or _cpu(item.get("cpu"))
    expected["resolution"] = normalize_resolution(item.get("resolution"))
    if not expected["cpu"] or not expected["gpu"] or type(item.get("dedicated_gpu")) is not bool:
        return None
    if bool(gpu_model(_text(col.get("gpu")))) != item["dedicated_gpu"]:
        return None
    if not spec["cpu"] or not spec["gpu"]:
        return None
    if any(not expected[k] or v and expected[k] not in v for k,v in spec.items()):
        return None
    if (col.get("family_only") or len(names) != 1 or any(len(v)!=1 for v in spec.values())
            or any(re.search(r"选配|可选|或|/|[+]|[\r\n]", col.get(k,"").split(",")[0])
                   or "\n" in col.get(k, "") for k in ("cpu","storage","memory","gpu","display"))
            or not _cpu(item.get("cpu")) or not _cpu(item.get("title"))
            or gpu_model(item.get("title"), integrated=True) != expected["gpu"]):
        return "series"
    return "sku"


def _store_sources(fact, now):
    """All three independent page roles must be present and current."""
    if (not allowed("荣耀", fact.get("shop_url")) or "/cn/shop/product/" not in fact["shop_url"]
            or not allowed("荣耀", fact.get("url")) or not fact["url"].endswith("/spec/")
            or fact.get("directory_url") != SEEDS["荣耀"][0] or not isinstance(fact.get("sku_id"), str)
            or not re.fullmatch(r"[1-9][0-9]{5,18}", fact["sku_id"])):
        return False
    for role in ("shop_", "directory_", ""):
        stamp = fact.get(role+"checked_at")
        if (not isinstance(stamp, str)
                or not re.fullmatch("[0-9a-f]{64}", str(fact.get(role+"sha256") or ""))):
            return False
        try:
            if not timedelta(0) <= now - datetime.fromisoformat(stamp) <= MAX_AGE:
                return False
        except (ValueError, TypeError):
            return False
    return True


def _store_weight(item, col, spec, now):
    """After _level matched, allow only weight tied to a single sold finish.

    The store specifies the hardware and colour. The spec sheet explicitly
    associates this finish with a weight, independently of refresh modes.
    """
    if (col["brand"] != "荣耀" or not _store_sources(col, now) or not oem_catalogs.finish_weight(col)
            or any(len(values) != 1 for key, values in spec.items() if key != "refresh_rate")
            or item.get("refresh_rate") not in spec["refresh_rate"]):
        return False
    raw = item.get("evidence") or {}
    title = _text(item["title"])
    # Require a single complete configuration and a final, literal colour token.
    suffix = re.fullmatch(r"[^()]+\(((?:Ultra|U)\s*[3579]\s*\d{3,5}H[XSK]?(?: Plus)?)"
                          r"/(\d+GB)/(\d+[GT]B)/(RTX\s*\d{4}(?:\s*Ti)?)/([^/()]+)\)", title, re.I)
    if (not suffix or suffix[5].strip() != col["variant"] or suffix.group(2, 3) != (col["memory"], col["storage"])
            or any(not isinstance(raw.get(k), str) or raw[k] == item["title"]
                   or re.search(r"选配|可选|或|[/|]", raw[k]) for k in ("cpu", "gpu"))
            or _cpu(suffix[1]) not in spec["cpu"] or _cpu(raw["cpu"]) not in spec["cpu"]
            or not _cpu(item.get("cpu")) or _cpu(item["cpu"])[:2] != _cpu(suffix[1])[:2]):
        return False
    return (set(gpu_models(suffix[4])) == spec["gpu"]
            and set(gpu_models(raw.get("gpu"), integrated=False)) == spec["gpu"])


def _read(key, raw):
    text = _text(raw)
    if not text or re.search(r"适配器|旅行重量|包装重量|选配|可选|不含电池",text):
        return None
    if key=="weight_kg":
        return parse_weight_kg(text)
    if key=="battery_wh":
        return parse_battery_wh(re.sub(r"(?i)whrs?\b","Wh",text))
    if re.search(r"峰值|峰亮度|HDR|测试条件",text,re.I):
        return None
    return extract_brightness(text)


def _identity(item):
    values = [item.get(k) for k in ("brand","title","source_url","cpu","gpu","dedicated_gpu","memory_gb",
                                     "storage_gb","screen_size","resolution","refresh_rate")]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def _compare_platforms(item, key, official):
    claims = defaultdict(set)
    for entry in item.get("field_evidence",{}).get(key, ()):
        source, url = entry.get("source"), entry.get("url")
        if (source and source == owner(url) and url == item.get("source_urls",{}).get(source)
                and time_key(entry.get("checked_at")) and type(entry.get("value")) in (int,float)):
            claims[source].add(entry["value"])
    same = sorted(name for name,values in claims.items() if values == {official})
    other = sorted(name for name,values in claims.items() if len(values)==1 and official not in values)
    return same, other


def _proof(col, key, raw, value, scope, status, note, item):
    out = {k:col[k] for k in ("model","url","checked_at","sha256","variant","sku_id",
                              "shop_url","shop_sha256","directory_url","directory_sha256",
                              "shop_checked_at","directory_checked_at") if col.get(k)}
    if scope=="sku":
        same, other = _compare_platforms(item, key, value)
        if same:
            note += "。数值相同的平台有" + "、".join(same)
        if other:
            note += "。数值不同的平台有" + "、".join(other)
        out.update(same_reading=same, different_reading=other)
    out.update(raw=raw, value=value, scope=scope, status=status, note=note, binding=_identity(item))
    return out


def _retained(item, key, fact, now, cohort):
    if (key not in FIELDS or not isinstance(fact,dict) or fact.get("binding")!=_identity(item)
            or not _eligible(item) or fact.get("cohort")!=cohort
            or not allowed(item["brand"], fact.get("url")) or not fact.get("raw") or not fact.get("model")
            or not re.fullmatch("[a-f0-9]{64}",str(fact.get("sha256","")))
            or (fact.get("scope"),fact.get("status")) not in {
                ("series","family_only"),("series","ambiguous"),("sku","confirmed"),("sku","disagrees")}):
        return False
    try:
        age=now-datetime.fromisoformat(fact["checked_at"])
    except (KeyError,ValueError,TypeError):
        return False
    if fact["scope"]=="sku":
        if item["brand"] == "荣耀":
            finish = fact.get("variant")
            if (key != "weight_kg" or not _store_sources(fact, now) or not isinstance(finish, str)
                    or not finish or not _text(item["title"]).endswith("/" + finish + ")")
                    or not fact["model"].endswith(" " + finish)
                    or not re.match(re.escape(finish) + r"[：:]", fact["raw"])):
                return False
        if (type(item.get(key)) not in (float,int) or type(fact.get("value")) not in (float,int)
                or _read(key, fact["raw"]) != fact["value"]
                or (fact["value"]==item[key]) != (fact["status"]=="confirmed")
                or _compare_platforms(item,key,fact["value"]) != (fact.get("same_reading"),fact.get("different_reading"))):
            return False
    return timedelta(0) <= age <= MAX_AGE


def apply_columns(payload, columns, now=None):
    """A per-field overlay. Never changes a platform reading, price, identity or eligibility."""
    now = now or datetime.now(timezone.utc)
    by_brand = defaultdict(list)
    for item in payload["items"]:
        by_brand[item["brand"]].append(item)
    # An unchanged product can acquire a competing SKU on the next increment.
    # Recheck from fresh documents whenever that reverse-match set changes.
    cohorts = {brand: hashlib.sha256(json.dumps(sorted(
        (_identity(row),bool(_eligible(row))) for row in rows)).encode()).hexdigest()
        for brand,rows in by_brand.items()}
    claims = defaultdict(list)
    for col in columns:
        brand = col["brand"]
        if not allowed(brand,col["url"]) or not col.get("family") or not col.get("model"):
            continue
        stamp = datetime.fromisoformat(col["checked_at"])
        if not stamp.tzinfo or not timedelta(0) <= now-stamp <= MAX_AGE:
            continue
        if not re.fullmatch("[0-9a-f]{64}",col["sha256"]):
            continue
        spec = _hardware(col)
        matched = [(item, level) for item in by_brand[brand] if (level:=_level(item,col,spec))]
        for item, level in matched:
            if len(matched) != 1:
                level = "series"
            elif level == "series" and _store_weight(item, col, spec, now):
                level = "weight"
            claims[id(item)].append((col, level))
    totals = Counter()
    for item in payload["items"]:
        values = item.get("manufacturer_evidence",{})
        cohort = cohorts[item["brand"]]
        values = {k:v for k,v in values.items() if _retained(item,k,v,now,cohort)}
        candidates = claims[id(item)]
        for key, raw_key in FIELDS.items():
            if not candidates:
                continue
            # Compare all independently compatible columns, not just those
            # whose disputed measurement happens to agree with the catalogue.
            readings = [(col,level,_read(key,col.get(raw_key))) for col,level in candidates
                        if key!="weight_kg" or not col.get("variant") or col["variant"] in item["title"]]
            observed = [(c,l,v) for c,l,v in readings if v is not None]
            if not observed:
                values.pop(key,None)
                continue
            unique = {v for _,_,v in observed}
            col,level,v = observed[0]
            if level == "weight":
                level = "sku" if key == "weight_kg" else "series"
            raw = col[raw_key][:500]
            if len(observed)!=len(readings) or len(unique)!=1:
                level,status,v = "series","ambiguous",None
                note = "候选配置有不同或缺失的读数，仅展示其中一列原文"
            elif len(readings)>1 or level=="series":
                level,status = "series","family_only"
                note = "相容型号列的共同说明，未唯一定位出厂配置"
            else:
                reading = item.get(key)
                if type(reading) not in (float,int):
                    continue
                status = "confirmed" if reading==v else "disagrees"
                note = "官网配置列与当前值一致" if status=="confirmed" else "官网配置列与当前值不同"
                if col.get("shop_url"):
                    note += "。商城标配与配色唯一匹配，仅按官网该配色核对重量，未确认具体面板"
                if "约" in raw:
                    note += "，官网为约数"
                if key in item.get("conflicts",{}):
                    note += "，保留来源分歧"
            fresh = _proof(col,key,raw,v,level,status,note,item)
            fresh["cohort"] = cohort
            if key!="weight_kg" and not col.get("shop_url"):
                fresh.pop("variant",None)
            if key not in values or datetime.fromisoformat(values[key]["checked_at"]) <= datetime.fromisoformat(fresh["checked_at"]):
                values[key] = fresh
        if values:
            item["manufacturer_evidence"] = values
            totals["linked"] += 1
            if any(v["scope"]=="sku" for v in values.values()):
                totals["sku"] += 1
        else:
            item.pop("manufacturer_evidence",None)
    return dict(totals)
