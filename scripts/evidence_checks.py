"""Compare like-for-like claims, without granting admission or changing a source value."""
from __future__ import annotations

from itertools import combinations
import re
import unicodedata

if __package__:
    from .crawler_utils import (_brightness_readings, port_clauses, _LINK_RATE, ambiguous_capacity, capacity_options, title_capacities, clean_text, measurement_range, normalize_resolution, parse_battery_wh,
                                parse_capacity_gb, parse_weight_kg)
else:
    from crawler_utils import (_brightness_readings, port_clauses, _LINK_RATE, ambiguous_capacity, capacity_options, title_capacities, clean_text, measurement_range, normalize_resolution, parse_battery_wh,
                               parse_capacity_gb, parse_weight_kg)


_CPU = re.compile(
    r"(?<![a-z0-9])(?P<line>ultra|u|ryzen|锐龙|r|i|core|酷睿)\s*(?P<tier>[3579])"
    r"(?:\s*processor)?[\s-]*(?P<part>\d{3,5}(?:hx|hk|hs|h|ul|up|u|y|g[147]))"
    r"(?:\s*(?P<edition>plus|3d))?(?![a-z0-9])", re.I)
_EDITION = re.compile(r"(?<!\d)\d{3,5}h[xks]?\s*(plus|3d)(?![a-z0-9])", re.I)
_PIXELS = re.compile(r"(?<![a-z0-9])\d{3,5}\s*[x×*]\s*\d{3,5}(?!\d)", re.I)


def _text(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _editions(row):
    fields = (row.get("cpu"), row.get("title"), (row.get("evidence") or {}).get("cpu"))
    return {v.lower() for field in fields for v in _EDITION.findall(_text(field))}


def cpu_edition_conflict(left, right):
    """A tagged CPU cannot borrow a matching base number from another edition."""
    a, b = _editions(left), _editions(right)
    return a != b or len(a) > 1


def cpu_claim(text):
    """Use only a fully written part, not a family, marketing name, or bare tier."""
    match = _CPU.search(re.sub(r"(?i)AMD(?=锐龙)", "AMD ", _text(text)))
    if not match:
        return None
    line = match["line"].lower()
    line = {"u": "ultra", "锐龙": "r", "ryzen": "r", "酷睿": "core"}.get(line, line)
    return line + match["tier"], match["part"].lower(), (match["edition"] or "").lower()


def resolution_claim(value):
    """Marketing names and lists of modes cannot disprove a pixel pair."""
    pixels = normalize_resolution(value)
    return pixels if re.fullmatch(r"\d{3,5}×\d{3,5}", pixels) else None


def title_disagreements(row):
    """Return explicit contradictions only. Missing/short forms cannot supply evidence."""
    title = _text(row.get("title"))
    raw = row.get("evidence") or {}
    issues = {}
    headline, detail, parsed = (cpu_claim(value) for value in (title, raw.get("cpu"), row.get("cpu")))
    if (headline and detail and headline != detail
            or parsed and any(v and (v[:2] != parsed[:2] or parsed[2] and parsed != v)
                               for v in (headline, detail))):
        issues["cpu"] = "处理器标题、参数原文或解析结果不一致"
    if capacity_options(title, title=True):
        issues["configuration"] = "商品标题列出多种容量，无法确定唯一配置"
    for field in ("memory_gb", "storage_gb"):
        if ambiguous_capacity(raw.get(field)):
            issues[field] = "来源列出多种容量或上限，不能作为确定容量"
    capacities = title_capacities(title)
    if capacities:
        for field, expected in zip(("memory_gb", "storage_gb"), capacities):
            observed = parse_capacity_gb(raw.get(field))
            if any(v and v != expected for v in (observed, row.get(field))):
                different = observed if observed and observed != expected else row[field]
                issues[field] = f"标题为 {expected} GB，参数为 {different} GB"
    for field, pattern in (("refresh_rate", r"(\d{1,4})\s*Hz"),
                           ("screen_size", r"(\d{1,2}(?:\.\d+)?)\s*(?:英?寸|吋)")):
        if row.get(field) and any(float(n) != row[field] for n in re.findall(pattern, title, re.I)):
            issues[field] = "商品标题与参数表的屏幕规格不一致"
    title_pixels = {normalize_resolution(p) for p in _PIXELS.findall(title)}
    measured = resolution_claim(row.get("resolution"))
    if measured and len(title_pixels)==1 and measured not in title_pixels:
        issues["resolution"] = "商品标题与参数表的分辨率不一致"
    return issues


_SPACE = re.compile(r"DCI[- ]?P3|Display[- ]?P3|sRGB|Adobe[- ]?RGB|NTSC|BT\.?2020", re.I)
_PERCENT = re.compile(r"\d+(?:\.\d+)?(?=\s*%)")
# Chinese suffixes such as 屏 and 面板 are word characters in Unicode.
_PANEL = re.compile(r"(?<![a-z])(?:Mini\s*-?\s*LED|AMOLED|OLED|LCD|IPS|VA|TN)(?![a-z])", re.I)
_WEIGHT_PART = re.compile(
    r"(?:(?P<out>(?:不|未|无)(?:包含|包括|含有?|计入?|附带|带有?|配备|带上|算入)|除去|去掉)|"
    r"(?P<included>包含|包括|含有?|连同|附带|带有?|加上|\+))"
    r"(?:原装|随附|标配|\d+w)?(?P<part>电源适配器|适配器|充电器|电源|外包装|包装|电池)")
_CONNECTOR = re.compile(r"雷电\s*[345]?|(?:Thunderbolt|TB)\s*[345]?|(?:USB|Type)[ -]?[AC](?![a-z0-9])|USB4", re.I)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_HISTORY = "历史合并记录"


def _compact(text):
    return re.sub(r"[\s-]+", "", clean_text(text)).casefold()


def _gamut(record):
    value = _text(record.get("value"))
    if measurement_range(value) or measurement_range(record.get("raw")):
        return None
    spaces = {_compact(v) for v in _SPACE.findall(value)}
    raw = _text(record.get("raw"))
    if not spaces:
        spaces = {_compact(v) for v in _SPACE.findall(raw)}
    numbers = {float(v) for v in _PERCENT.findall(value)}
    if len(numbers) != 1 or len(spaces) != 1:
        return None
    metric = "volume" if re.search(r"容积|体积|volume", raw + value, re.I) else "coverage"
    return (next(iter(spaces)), metric), next(iter(numbers))


def _panel_set(value):
    text = _text(value)
    if (re.search(r"选配|可选|不支持|不采用|不是", text)
            or any(text[:m.start()].rstrip().endswith("非") for m in _PANEL.finditer(text))):
        return set()
    kinds = {_compact(v) for v in _PANEL.findall(text)}
    if (len(kinds & {"ips", "tn", "va"}) > 1
            or kinds & {"oled", "amoled"} and kinds - {"oled", "amoled"}):
        return set()
    return kinds


def _weight_scope(record):
    """Extract a single stated measurement basis, preserving unknown/mixed cases."""
    text = _compact(record.get("raw") or record["value"])
    if re.search(r"是否|可选|选配|不详|未知|未注明|\?", text):
        return None
    scopes = set()
    for m in _WEIGHT_PART.finditer(text):
        part = m["part"]
        if part == "电池":
            scopes.add("without_battery" if m["out"] else "with_battery")
        elif part.endswith("包装"):
            scopes.add("unpacked" if m["out"] else "packaged")
        else:
            scopes.add("device" if m["out"] else "with_adapter")
    # Consume both positive and negative clauses. In particular, 不含适配器
    # cannot count as 含适配器, even if followed by another measurement.
    rest = _WEIGHT_PART.sub("", text)
    if re.search(r"适配器|充电器|电源|电池|不|未|无", rest):
        return None
    if re.search(r"旅行|出行|携带重", rest):
        scopes.add("travel")
    if re.search(r"包装|整包|毛重", rest):
        scopes.add("packaged")
    if re.search(r"裸机|裸重|净重|机身重", rest):
        scopes.add("device")
    # Two unqualified measurements can still disagree as reported values;
    # neither supplies an explicit basis to compare against a scoped one.
    if not scopes:
        return "unspecified"
    if len(scopes) == 1:
        return next(iter(scopes))
    # A single explicitly qualified measurement can be compared to the
    # same scope. Do not flatten alternatives or distinct weighing bases.
    if scopes == {"travel", "with_adapter"} and not re.search(r"[或/、;与]", text):
        return "travel_with_adapter"
    return None


def _port_readings(raw):
    """Only attach a stated line rate to its own connector in the same clause."""
    result = {}
    for section in port_clauses(raw):
        start = 0
        for rate in _LINK_RATE.finditer(section):
            scope = section[start:rate.start()]
            start = rate.end()
            ports = {_compact(v).replace("type", "usb").replace("雷电", "tb").replace("thunderbolt", "tb")
                     for v in _CONNECTOR.findall(scope)}
            if len(ports) != 1:
                continue
            port = next(iter(ports))
            side = re.findall(r"左侧|右侧|后侧|前侧", scope)
            result.setdefault((port, side[-1] if side else ""), set()).add(float(rate[1]))
    return result


def _number(value):
    text = _text(value)
    return float(text) if _NUMBER.fullmatch(text) else value


def _different(key, left, right):
    """Return (contradiction, explanation), distinguishing scope from disagreement."""
    a, b = left["value"], right["value"]
    if key == "cpu":
        x, y = [cpu_claim(e.get("raw")) or cpu_claim(e["value"]) for e in (left, right)]
        if not x or not y:
            return False, "处理器标注不完整，需核对原文" if _compact(a) != _compact(b) else ""
        return x != y, ""
    if key == "resolution":
        x,y=resolution_claim(a),resolution_claim(b)
        if x and y:
            return x!=y, ""
        return False, "分辨率标称或多档模式无法与单一像素值直接比较" if a!=b else ""
    if key in {"battery_wh", "weight_kg"}:
        parser = parse_weight_kg if key == "weight_kg" else parse_battery_wh
        if key == "weight_kg":
            first, second = _weight_scope(left), _weight_scope(right)
            if first is None or first != second:
                return False, "重量口径不同或不明确，需重查参数原文"
        x, y = [parser(e.get("raw")) if e.get("raw") else parser(e["value"]) or _number(e["value"])
                for e in (left, right)]
        if not all(type(v) in (int, float) for v in (x, y)):
            return False, "缺少可比较的单位，需重查参数原文"
        return x != y, "换算单位后读数相同" if x == y and a != b else ""
    if key in {"brightness", "hdr_brightness"}:
        if any(measurement_range(e.get("raw") or e["value"]) for e in (left,right)):
            return False, "亮度读数为范围，不能采用端点"
        for e in (left, right):
            raw = _text(e.get("raw"))
            # A mislabeled peak must never compete with a normal reading.
            modes = set()
            for clause in raw.split(";"):
                label, _, value = clause.rpartition(":")
                for mode, number in _brightness_readings(label, value):
                    if number == _number(e["value"]):
                        modes.add(mode)
            if modes and key not in modes:
                return False, "峰值与常规亮度口径不同，需重查参数原文"
    if key == "port_bandwidth_gbps":
        x, y = (_port_readings(e.get("raw")) for e in (left, right))
        for port in x.keys() & y.keys():
            if len(x[port]) == len(y[port]) == 1 and x[port] != y[port]:
                return True, "相同种类和位置的接口速率读数不同"
        if any(measurement_range(e.get("raw")) for e in (left, right)):
            return False, "接口速率含范围或备选读数，无法确认单一速率"
        return False, "接口标注范围不同，不能将各来源列出的最高速率直接比较" if a != b else ""
    if key == "color_gamut":
        x, y = _gamut(left), _gamut(right)
        if not x or not y:
            return False, "色彩空间或覆盖比例未写明，保留读数待核"
        if x[0] != y[0]:
            return False, "色彩空间或测量口径不同，保留读数待核"
        return x[1] != y[1], "同色彩空间比例相同，书写格式不同" if a != b and x[1] == y[1] else ""
    if key == "screen_type":
        x, y = _panel_set(a), _panel_set(b)
        if x and x == y and a != b and _compact(a).removesuffix("屏") == _compact(b).removesuffix("屏"):
            return False, "相同面板技术的不同写法"
        if x and y and x != y and x | y <= {"lcd", "ips", "va", "tn", "miniled"}:
            technologies = {"ips", "va", "tn"}
            if not (x & technologies and y & technologies and not x & y & technologies):
                return False, "液晶、面板技术与背光描述层级不同，可以同时成立"
        if x and y and x | y <= {"oled", "amoled"}:
            return False, "OLED 与 AMOLED 属于上下位描述" if a != b else ""
        if a != b and (not x or not y or x == y):
            return False, "面板营销名称或表面处理不同，不能据此判定面板技术冲突"
    if _number(a) == _number(b):
        return False, ""
    if key in {"screen_type", "storage_protocol"} and _compact(a) == _compact(b):
        return False, "书写格式不同，规格相同"
    return True, ""


def _kind(left, right, direct):
    if _HISTORY in (left.get("source"), right.get("source")):
        return "historical"
    a, b = direct(left), direct(right)
    if not a or not b:
        return "uncertain"
    return "cross_source" if a != b else "within_source"


def compare_reports(key, entries, direct):
    """Direct means that the dated fact is bound to the registered native URL."""
    kinds, notes = set(), set()
    for left, right in combinations(entries, 2):
        different, explanation = _different(key, left, right)
        if explanation:
            notes.add(explanation)
        if not different:
            continue
        kinds.add(_kind(left, right, direct))
        if not left.get("raw") or not right.get("raw"):
            notes.add("缺少完整参数原文，测量口径待核")
    kind = next((k for k in ("cross_source", "within_source", "historical", "uncertain") if k in kinds), None)
    return kind, "。".join(sorted(notes))


def issue_kind(entries, direct):
    """Classify an already established contradiction, including historical mixtures."""
    if any(e.get("source") == _HISTORY for e in entries):
        return "historical"
    sources = {direct(e) for e in entries}
    if not sources or None in sources:
        return "uncertain"
    return "within_source" if len(sources) == 1 else "cross_source"
