#!/usr/bin/env python3
"""Merge crawler outputs, deduplicate identities, and enforce publication rules."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

if __package__:
    from .crawler_utils import clean_catalog_fields, keyboard_states, normalize_resolution
    from .pc_reviewed import detach_disproved_link
    from .evidence_checks import cpu_edition_conflict
    from .zol_provenance import HISTORY, checkpoint, index_snapshot, repair_observation, restore_core
    from .catalog_quality import KEYBOARD, coerce_bool as _coerce_bool, collect_reports, enrich_item, gpu_signature, gpu_readings, keyboard_status
    from .hardware_blocklist import blocked_hardware_reasons, load_hardware_blocklist
else:
    from crawler_utils import clean_catalog_fields, keyboard_states, normalize_resolution
    from pc_reviewed import detach_disproved_link
    from evidence_checks import cpu_edition_conflict
    from zol_provenance import HISTORY, checkpoint, index_snapshot, repair_observation, restore_core
    from catalog_quality import KEYBOARD, coerce_bool as _coerce_bool, collect_reports, enrich_item, gpu_signature, gpu_readings, keyboard_status
    from hardware_blocklist import blocked_hardware_reasons, load_hardware_blocklist

SOURCE_ALIASES = {
    "zol": "ZOL",
    "中关村": "ZOL",
    "中关村在线": "ZOL",
    "zol中关村在线": "ZOL",
    "detail.zol.com.cn": "ZOL",
    "jd": "JD",
    "jd.com": "JD",
    "京东": "JD",
    "京东商城": "JD",
    "京东自营": "JD",
    "机械师": "Machinike",
    "Machinike": "Machinike",
    "machenike": "Machinike",
    "pconline": "PConline",
    "太平洋电脑网": "PConline",
    "太平洋": "PConline",
}

BRAND_ALIASES = {
    "lenovo": "联想",
    "thinkpad": "ThinkPad",
    "asus": "华硕",
    "acer": "宏碁",
    "dell": "戴尔",
    "hp": "惠普",
    "huawei": "华为",
    "honor": "荣耀",
    "xiaomi": "小米",
    "msi": "微星",
    "microsoft": "微软",
    "机械革命": "机械革命",
    "机械师": "机械师",
    "apple": "苹果",
    "colorful": "七彩虹", "hasee": "神舟", "thunderobot": "雷神",
    "mechrevo": "机械革命", "machenike": "机械师", "thinkbook": "ThinkBook",
    "七彩虹": "七彩虹", "雷神": "雷神", "神舟": "神舟", "吾空": "吾空",
    "火影": "火影", "未来人类": "未来人类", "玄派": "玄派",
}

# JD marketing titles prepend a vendor sub-brand (OMEN/ROG/iGame/来酷) that
# catalog sources omit.  Stripping a leading sub-brand token lets a JD row
# join the same model family as ZOL/PConline without touching the identity
# key's CPU/brand components.  Mappings are brand-scoped so unrelated tokens
# are never stripped.
JD_SUBBRAND_TOKENS = {
    "惠普": ("omen",),
    "华硕": ("rog", "玩家国度"),
    "联想": ("来酷",),
    "七彩虹": ("igame",),
}

LOW_POWER_SUFFIXES = ("UL", "UP", "G1", "G4", "G7", "U", "Y")
PERFORMANCE_SUFFIXES = ("HX", "HS", "HK", "H")
PORTABLE_CATEGORY_PATTERN = re.compile(
    r"(?:notebook|laptop|笔记本|游戏本|移动工作站|barebone|准系统)",
    re.I,
)
PORTABLE_FORM_PATTERN = re.compile(
    r"(?:notebook|laptop|笔记本|游戏本|移动工作站|便携电脑|barebone|准系统)",
    re.I,
)
ODM_PATTERN = re.compile(r"(?:CLEVO|蓝天|COMPAL|仁宝)", re.I)
CHASSIS_PATTERN = re.compile(r"(?:模具|机模|chassis|barebone|准系统)", re.I)
DESKTOP_PRODUCT_PATTERN = re.compile(
    r"(?:台式(?:机|电脑|整机)|桌上型电脑|desktop\s+(?:computer|PC|tower)|"
    r"mini\s*PC|迷你主机|\bNUC\b|一体机)",
    re.I,
)
DESKTOP_CPU_EVIDENCE_PATTERN = re.compile(
    r"(?:desktop[- ](?:range|class|grade)?\s*(?:CPU|processor|Ryzen)?|"
    r"桌面级(?:CPU|处理器)|台式(?:机)?CPU|socketed\s+(?:desktop\s+)?CPU|"
    r"\bLGA\s*\d{3,4}\b|\bAM[45]\b)",
    re.I,
)
POSSIBLE_SUFFIXLESS_DESKTOP_CPU_PATTERN = re.compile(
    r"(?:i[3579][-\s]?\d{4,5}|(?:Ryzen|锐龙|R)\s*[3579]?\s*[- ]?\d{4,5})",
    re.I,
)


JD_PROMO_PREFIX_PATTERN = re.compile(r"^(?:【[^】]*】\s*)+")
JD_BRAND_PAREN_PATTERN = re.compile(r"^([^\s（(]{1,16})[（(]([A-Za-z0-9 .&\-]{1,24})[）)]\s*")
JD_CONFIG_STOP_PATTERN = re.compile(
    r"(?:"
    # CPU: i7-14650HX / 13代酷睿i7-13650HX / Ultra 7 255HX / Ryzen 9 7945HX / 锐龙R9
    r"(?:\d{1,2}\s*代)?(?:酷睿|锐龙)?\s*(?:i[3579]|Ultra\s*[3579])\s*[- ]?\s*\d{3,5}[A-Za-z]{0,4}"
    r"|(?:Ryzen|锐龙)\s*(?:R?[3579]\s*)?\d{4,5}[A-Za-z]{0,4}"
    # GPU
    r"|\b(?:RTX|GTX)\s*\d{3,4}\w?|\bRadeon\s*RX|\bArc\s*A?\d{3,4}"
    # memory / storage capacities: 16G, 16GB, 1T, 1TB, 512G固态硬盘, 16G运行内存
    r"|\b\d+(?:\.\d+)?\s*(?:TB|GB)(?=$|[\s+/]|固态|硬盘)"
    r"|\b\d+(?:\.\d+)?\s*[TG](?=$|[\s+/]|固态|硬盘|内存|运行)"
    # screen size / resolution / refresh rate
    r"|\d{2}(?:\.\d+)?\s*英寸"
    r"|\b\d{3,4}\s*[xX×]\s*\d{3,4}\b|\b\d+(?:\.\d+)?\s*K(?=\s|$)|\b\d{3,4}P(?=\s|$)"
    r"|\b\d{2,4}\s*Hz"
    # marketing category words that never belong to a model name
    r"|电竞|游戏本|笔记本电脑|笔记本|轻薄本|办公本|工作站|台式机|一体机|迷你主机|设计师"
    # trailing colour words
    r"|[黑白灰银蓝红绿紫金粉橙棕]色"
    r")",
    re.I,
)


def clean_jd_title_identity(title: Any) -> str:
    """Extract the real model name from a JD marketing title.

    JD search titles wrap configuration noise (CPU, GPU, RAM, storage,
    colour, category words) around the model name and prefix it with a
    brand label such as ``联想(Lenovo)``.  Catalog sources expose the bare
    model, so JD rows can only join them after this noise is removed.
    Unknown titles fall back to the original text; identity matching stays
    fail-closed downstream.
    """

    original = unicodedata.normalize("NFKC", str(title or "")).strip()
    text = JD_PROMO_PREFIX_PATTERN.sub("", original)
    brand_match = JD_BRAND_PAREN_PATTERN.match(text)
    if brand_match:
        text = text[brand_match.end():]
    stop = JD_CONFIG_STOP_PATTERN.search(text)
    if stop:
        text = text[: stop.start()]
    cleaned = re.sub(r"\s+", " ", text).strip().strip("()（）")
    return cleaned or original


KEYBOARD_FACTS_PATH = Path(__file__).resolve().parent.parent / "config" / "keyboard_facts.json"


def load_keyboard_facts(path: str | Path = KEYBOARD_FACTS_PATH) -> list[dict]:
    """加载官网键盘事实表；文件不存在时返回空列表（不阻断 merge）。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def _title_series_size(title: str) -> tuple[str, str]:
    """从爬虫标题提取系列词与尺寸，用于事实表匹配（与采集脚本同一套规则）。"""
    text = str(title or "")

    def _plausible(match: "re.Match") -> str:
        try:
            value = float(match.group(1))
        except (TypeError, ValueError):
            return ""
        return f"{match.group(1)}英寸" if 10 <= value <= 18 else ""

    size_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:英?寸|英寸|inch|吋)", text, re.I)
    if size_m:
        size = _plausible(size_m)
        if size:
            return text, size
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?=(?:酷睿版|锐龙版|Ultra|Pro|Plus|Max|AI|游戏本|商务本)\b)", text, re.I):
        size = _plausible(m)
        if size:
            return text, size
    return text, ""


def _compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).casefold()


def _official_scope(title, fact):
    """Keep model digits and binding qualifiers, including Pro vs Ultra and years."""
    from urllib.parse import urlsplit
    sites = {"hp-official": ("www.hpstore.cn", r"惠普(?:\(hp\))?|hp"),
             "mechrevo-official": ("www.mechrevo.com", r"机械革命|mechrevo")}
    host, brand = sites.get(fact.get("source"), ("", ""))
    url = urlsplit(fact.get("page_url", ""))
    if (not host or url.scheme != "https" or url.netloc != host or url.query or url.fragment
            or not re.fullmatch(r"/[\w-]+\.html" if host == "www.hpstore.cn" else r"/cn/products/[\w-]+", url.path)):
        return False
    model = fact.get("model", "")
    series = _compact(fact.get("series"))
    text, size = _title_series_size(title)
    if not series or not size or size != fact.get("size_inch") or not model:
        return False
    if len(fact.get("page_urls", [])) > 1:
        # Old tables collapsed several product pages. The first URL cannot
        # vouch for the concatenated keyboard description.
        return False
    label = _compact(text).replace("(hp)", "").split("(", 1)[0]
    if not re.match(brand, label) or not re.search(brand, _compact(model)):
        return False
    body = re.sub(r"^(?:" + brand + r")(?:hyperx|omen)?", "", label)
    if not body.startswith(series) or series not in _compact(model):
        return False
    if re.match(r"[0-9a-z]", body[len(series):]) and not re.match(
            r"(?:pro|ultra|plus|max|air|" + re.escape(size[:-2]) + r"(?!\d))", body[len(series):]):
        return False

    def qualifiers(name):
        base = _compact(name).replace("(hp)", "")
        # Parentheses can denote an edition as well as hardware. Remove only
        # explicit CPU/GPU identifiers before checking edition tokens.
        base = re.sub(r"(?:core)?ultrax?[3579]-?\d{3,5}h[xks]?(?:plus)?|rtxpro\d{3,4}", "", base)
        return re.findall(r"pro|air|max|plus|ultra|slim|neo|lite|mini|se(?![a-z])|"
                          r"20\d\d(?!\d)|[一二三四五六七八九十\d]+代", base)

    # Product editions can follow the family in Chinese or be parenthesized.
    # An unspecified family-level fact may be found for inspection, but
    # bound_keyboard_fact requires every edition marker for publication.
    title_editions, model_editions = _editions(title), _editions(model)
    if title_editions and model_editions and title_editions != model_editions:
        return False
    if qualifiers(model) != qualifiers(title):
        return False
    codes = re.findall(r"\b[a-z]{2}\d{4}[a-z]{2}\b", model, re.I)
    if codes and not all(code.lower() in _compact(title) for code in codes):
        return False
    return True


def _editions(name):
    # Keep every Chinese edition label, even one not yet seen in a catalogue.
    text = unicodedata.normalize("NFKC", str(name or "")).casefold()
    text = re.sub(r"(?:第?[一二三四五六七八九十\d]+代|20\d{2}款?|\d+(?:\.\d+)?英?寸)", " ", text)
    return set(re.findall(r"(?:锐龙|酷睿|英特尔|骁龙|ryzen|amd|intel)(?:\s*pro)?|"
                          r"[\u4e00-\u9fff]{1,12}版", text))


def keyboard_fact_for(title: str, facts: list[dict] | None = None) -> dict | None:
    facts = load_keyboard_facts() if facts is None else facts
    matches = [fact for fact in facts if title and _official_scope(title, fact)]
    return matches[0] if len(matches) == 1 else None


def bound_keyboard_fact(row, facts=None):
    fact = keyboard_fact_for(str(row.get("title", "")), facts)
    if not fact or (row.get("screen_size") and float(row["screen_size"]) != float(fact["size_inch"][:-2])):
        return None
    if _editions(fact["model"]) != _editions(row.get("title")):
        return None
    for field in ("cpu", "gpu", "memory_gb", "storage_gb", "resolution", "refresh_rate"):
        if fact.get(field) is not None and fact[field] != row.get(field):
            return None
    brand = normalize_brand(row.get("brand"))
    required = {"hp-official": "惠普", "mechrevo-official": "机械革命"}[fact["source"]]
    if brand and brand != required:
        return None
    return fact


def verified_keypad(row):
    proof = row.get("official_keypad") or {}
    if row.get("official_verified") is not True or not isinstance(proof, dict):
        return False
    fact = bound_keyboard_fact(row)
    return bool(fact and fact.get("numeric_keypad") is True
                and proof.get("url") == fact["page_url"] and proof.get("text") == fact["keyboard_text"]
                and keyboard_states(fact["keyboard_text"])["numeric_keypad"] == "yes")


def apply_keyboard_facts(merged: dict[str, Any], facts: list[dict] | None = None) -> dict[str, Any]:
    """Only a uniquely scoped, explicit, per-field reading can fill an unknown."""
    merged.pop("official_verified", None)
    merged.pop("official_keypad", None)
    if all(merged.get(key) is not None for key in KEYBOARD) and not (
            merged.get("screen_size") and float(merged["screen_size"]) <= 15.5):
        return merged
    fact = bound_keyboard_fact(merged, facts)
    if not fact:
        return merged
    evidence = merged.setdefault("evidence", {})
    text = fact.get("keyboard_text", "")
    states = keyboard_states(text)
    if (fact.get("numeric_keypad") is True and states["numeric_keypad"] == "yes"
            and keyboard_status(merged, "numeric_keypad") not in {"optional", "no", "conflict"}):
        merged["official_verified"] = True
        merged["official_keypad"] = {"url": fact["page_url"], "text": text}
    for field in KEYBOARD:
        if (merged.get(field) is not None or fact.get(field) is not True or states[field] != "yes"
                or keyboard_status(merged, field) in {"no", "optional", "conflict"}
                or keyboard_states(evidence.get(field) or "")[field] != "unknown"):
            continue
        merged[field] = True
        evidence[field + "_fact"] = text
        evidence[field + "_fact_url"] = fact["page_url"]
        if fact.get("checked_at"):
            evidence[field + "_checked_at"] = fact["checked_at"]
        merged["keyboard_fact_sources"] = [fact["source"]]
    return merged


def recheck_keyboard(row):
    """Rebuild prior derived values instead of grandfathering a stale official match."""
    evidence = row.get("evidence") or {}
    row["dedicated_gpu"] = _coerce_bool(row.get("dedicated_gpu"))
    row.pop("keyboard_fact_sources", None)
    row.pop("official_verified", None)
    row.pop("official_keypad", None)
    for field in KEYBOARD:
        if field + "_fact" in evidence or field + "_fact_url" in evidence:
            row[field] = None
            for suffix in ("_fact", "_fact_url", "_checked_at"):
                evidence.pop(field + suffix, None)
        if field in evidence:
            status = keyboard_states(evidence.get(field) or "")[field]
            if status == "no":
                row[field] = False
            elif status != "yes" and row.get(field) is True:
                row[field] = None
        reports = row.get("field_evidence", {})
        if field in reports:
            reports[field] = [obs for obs in reports[field] if obs["source"] != "品牌官网"]
    return apply_keyboard_facts(row)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_records(path: str | Path) -> list[dict[str, Any]]:
    if not Path(path).exists():
        print(f"skipping missing raw source: {path}", file=sys.stderr)
        return []
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "laptops", "records", "data"):
            if isinstance(payload.get(key), list):
                return payload[key]
    raise ValueError(f"{path}: expected a JSON array or an object containing items")


def normalize_source_name(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    compact = re.sub(r"[\s_-]+", "", text).lower()
    for alias, canonical in SOURCE_ALIASES.items():
        if compact == re.sub(r"[\s_-]+", "", alias).lower():
            return canonical
    return text.upper() if text else "UNKNOWN"


def atomic_sources(record: dict[str, Any]) -> list[str]:
    values: list[Any] = []
    raw = record.get("atomic_source_names")
    if isinstance(raw, list):
        values.extend(raw)
    elif raw:
        values.append(raw)
    raw_source = record.get("source")
    if isinstance(raw_source, list):
        values.extend(raw_source)
    elif raw_source:
        values.extend(re.split(r"[,，+|/]", str(raw_source)))
    return sorted(
        {normalize_source_name(value) for value in values if str(value).strip()}
        - {"UNKNOWN"}
    )


def normalize_brand(value: Any, title: str = "") -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    probe = (text or title).lower()
    for alias, canonical in BRAND_ALIASES.items():
        if alias.lower() in probe:
            return canonical
    return text


def _identity_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    text = re.sub(r"\b(?:16|24|32|64)gb\b", "", text)
    text = re.sub(r"\b(?:512gb|[124]tb)\b", "", text)
    text = re.sub(r"\b(?:rtx|gtx)\s*\d{3,4}(?:\s*ti)?\b", "", text)
    text = re.sub(r"[\W_]+", "", text.replace("+", "plus"))
    return text


def explicit_model_years(title):
    """Expand only explicitly labelled two-digit model years, never sizes or chip numbers."""
    title = unicodedata.normalize("NFKC",str(title or ""))
    return re.sub(r"(?<![A-Za-z0-9.])(?:20)?([12]\d)(?:年款|款)", r"20\1", title)


def canonical_model_family(record: dict[str, Any]) -> str:
    """Return the source-independent product family used for identity.

    Catalog sources put configuration details after a parenthesis, but those
    details differ in ordering and completeness between sites.  Keeping the
    whole display title therefore prevents the same model and CPU from ever
    meeting in one merge group.  Strip only a leading, verified brand label
    and the parenthesized configuration suffix; model tokens such as Y7000P
    remain intact.
    """

    raw = (
        record.get("model_identity")
        or record.get("model")
        or record.get("title")
        or record.get("name")
    )
    text = unicodedata.normalize("NFKC", str(raw or "")).strip()
    sources = set(atomic_sources(record))
    if not record.get("model_identity"):
        if sources.intersection({"ZOL", "PConline"}):
            text = re.split(r"[（(]", text, maxsplit=1)[0].strip()
        elif sources == {"JD"}:
            text = clean_jd_title_identity(text)
        elif sources == {"Machinike"}:
            # 机械师官网 SKU 标题剥离 SKU 配置词（CPU/GPU 代号、配色、版本词）
            _sku_tokens = (
                "R[579]", "U[3579]", "i[3579]", "13代", "11代", "202[3-6]款?",
                r"\d{3,4}(?:Ti)?", "星釉白", "星釉黑", "新", "Pro", "Air", "Plus", "Max",
            )
            _prev = None
            while _prev != text:
                _prev = text
                for _tok in _sku_tokens:
                    _pat = r"\s+" + _tok + r"[\s\u3000]*"
                    text = re.sub(_pat, " ", text)
            text = text.strip()


    text = re.sub(r"(?:/(?:\d+(?:\.\d+)?K屏?|\d+Hz|OLED))+$", "", text, flags=re.I)
    family = _identity_text(text)
    canonical_brand = normalize_brand(
        record.get("brand"), str(record.get("title", ""))
    )
    brand_labels = {canonical_brand}
    brand_labels.update(
        alias for alias, canonical in BRAND_ALIASES.items() if canonical == canonical_brand
    )
    for label in sorted(brand_labels, key=len, reverse=True):
        prefix = _identity_text(label)
        if prefix and family.startswith(prefix):
            family = family[len(prefix):]
            break
    for token in JD_SUBBRAND_TOKENS.get(canonical_brand, ()):
        token_text = _identity_text(token)
        if token_text and family.startswith(token_text):
            family = family[len(token_text):]
            break
    # MSE 增强：剥离源站常见 CPU/品牌前缀词（PConline 加"酷睿"，ZOL 省略）
    for _tok in ("酷睿", "intel", "英特尔"):
        if family.startswith(_tok):
            family = family[len(_tok):]
            break
    # 营销后缀归一：AI元启/元启 等（ZOL 标题特有，同机型无此后缀时也应匹配）
    for _tok in ("ai元启", "元启", "ai全能本"):
        if family.endswith(_tok):
            family = family[: -len(_tok)]
            break

    return family or _identity_text(text)


def set_series(row):
    brand = normalize_brand(row.get("brand"), str(row.get("title", "")))
    row["brand"] = brand
    family = canonical_model_family(row)
    name = str(row.get("model_identity") or row.get("model") or row.get("title", ""))
    row["series_key"] = _compact(brand) + "|" + family
    row["series_name"] = re.split(r"[(（]", name)[0].strip() or family


def build_identity_key(record: dict[str, Any]) -> str:
    """Build a stable cross-source key from brand and model.

    Source-specific product/SKU IDs are intentionally excluded, because they
    cannot deduplicate the same configuration across ZOL and JD.
    """

    brand = normalize_brand(record.get("brand"), str(record.get("title", "")))
    model = canonical_model_family(record)
    cpu = canonical_cpu_identity(record)
    base = "|".join((_identity_text(brand), model, cpu))
    if base.replace("|", ""):
        return hashlib.sha256(base.encode("utf-8")).hexdigest()[:24]
    raise ValueError("record has no usable brand/model/title identity")


def canonical_cpu_identity(record: dict[str, Any]) -> str:
    """Normalize vendor aliases used for the same CPU in catalog titles."""

    value = unicodedata.normalize(
        "NFKC",
        " ".join(
            str(record.get(field) or "") for field in ("cpu", "model", "title")
        ),
    )
    suffix = r"(HX|HS|HK|H|UL|UP|U|Y|G[147])"
    patterns = (
        (
            rf"(?:Intel|英特尔)?\s*(?:Core|酷睿)?\s*Ultra\s*([3579])"
            rf"\s*[- ]?(\d{{3,5}})\s*{suffix}\b",
            lambda match: f"intel-ultra{match[1]}-{match[2]}{match[3]}",
        ),
        (
            rf"(?:Intel|英特尔)?\s*(?:Core|酷睿)?\s*i([3579])"
            rf"\s*[- ]?(\d{{3,5}})\s*{suffix}\b",
            lambda match: f"intel-i{match[1]}-{match[2]}{match[3]}",
        ),
        (
            rf"(?:AMD)?\s*(?:Ryzen|锐龙|R)\s*([3579])"
            rf"\s*[- ]?(\d{{4,5}})\s*{suffix}\b",
            lambda match: f"amd-r{match[1]}-{match[2]}{match[3]}",
        ),
    )
    for pattern, render in patterns:
        match = re.search(pattern, value, flags=re.I)
        if match:
            return render(match).lower()
    family_patterns = (
        (r"\b(?:AMD)?\s*(?:Ryzen|锐龙|R)\s*([3579])\b", lambda m: f"amd-r{m.group(1)}"),
        (r"\b(?:Intel|英特尔)?\s*(?:Core|酷睿)?\s*i([3579])\b", lambda m: f"intel-i{m.group(1)}"),
        (r"\b(?:Intel|英特尔)?\s*(?:Core|酷睿)?\s*Ultra\s*([3579])\b", lambda m: f"intel-ultra{m.group(1)}"),
    )
    for pattern, render in family_patterns:
        match = re.search(pattern, value, flags=re.I)
        if match:
            return render(match).lower()
    return _identity_text(extract_cpu_model(record.get("cpu")))


def extract_cpu_model(text: Any) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).strip()
    patterns = (
        r"(?<![A-Za-z0-9])(?:i[3579]|Ultra\s*[3579])[-\s]?\d{3,5}(?:HX|HS|HK|H|UL|UP|U|Y|G[147])(?![A-Za-z0-9])",
        r"(?<![A-Za-z0-9])(?:Ryzen|锐龙)\s*[3579]?\s*\d{4,5}(?:HX|HS|HK|H|UL|UP|U|Y)(?![A-Za-z0-9])",
                r"(?<![A-Za-z0-9])R[579]\s*-\s*\d{4,5}(?:HX|HS|HK|H|UL|UP|U|Y)(?![A-Za-z0-9])",
        r"\b\d{4,5}(?:HX|HS|HK|H|UL|UP|U|Y)\b",
        r"(?<![A-Za-z0-9])i[3579][-\s]?\d{4,5}(?:KS|KF|K|F)\b",
        r"\b(?:Ryzen|锐龙|R)\s*[3579]?\s*[- ]?\d{4,5}(?:X3D|XT|X|G)\b",
    )
    for pattern in patterns:
        match = re.search(pattern, value, flags=re.I)
        if match:
            return re.sub(r"\s+", " ", match.group(0)).strip()
    return value


def classify_cpu_voltage(cpu: Any) -> str:
    """Classify CPU conservatively. Unknown/bare models are never publishable."""

    model = extract_cpu_model(cpu).upper().replace(" ", "")
    for suffix in LOW_POWER_SUFFIXES:
        if re.search(rf"{re.escape(suffix)}(?:\b|$)", model):
            return "low_power"
    for suffix in PERFORMANCE_SUFFIXES:
        if re.search(rf"\d{{3,5}}{re.escape(suffix)}$", model):
            return "high_performance" if suffix in {"HX", "HK"} else "standard_performance"
    if re.search(
        r"(?<![A-Z0-9])I[3579][-\s]?\d{4,5}(?:KS|KF|K|F)\b", model
    ):
        return "desktop_performance"
    if re.search(
        r"\b(?:RYZEN|锐龙|R)\s*[3579]?\s*[- ]?\d{4,5}(?:X3D|XT|X|G)\b",
        model,
    ):
        return "desktop_performance"
    return "unknown"


def _desktop_cpu_has_portable_product_form(record: dict[str, Any]) -> bool:
    evidence = record.get("evidence")
    evidence_text = (
        " ".join(str(value) for value in evidence.values() if value)
        if isinstance(evidence, dict)
        else ""
    )
    category = str(record.get("source_category") or "")
    form = " ".join(
        str(value)
        for value in (
            record.get("title"),
            record.get("model"),
            record.get("product_form"),
            evidence_text,
        )
        if value
    )
    if DESKTOP_PRODUCT_PATTERN.search(form):
        return False
    category_confirmed = bool(PORTABLE_CATEGORY_PATTERN.search(category))
    explicit_form = bool(PORTABLE_FORM_PATTERN.search(form))
    odm_chassis_form = bool(
        ODM_PATTERN.search(form) and CHASSIS_PATTERN.search(form)
    )
    return category_confirmed and (explicit_form or odm_chassis_form)


def _record_cpu_voltage(record: dict[str, Any]) -> str:
    voltage = classify_cpu_voltage(record.get("cpu"))
    if voltage != "unknown":
        return str(voltage)
    evidence = record.get("evidence")
    cpu_evidence = (
        str(evidence.get("cpu") or "") if isinstance(evidence, dict) else ""
    )
    cpu_text = str(record.get("cpu") or "")
    if (
        POSSIBLE_SUFFIXLESS_DESKTOP_CPU_PATTERN.search(cpu_text)
        and DESKTOP_CPU_EVIDENCE_PATTERN.search(cpu_evidence)
    ):
        return "desktop_performance"
    return "unknown"


def _confirmed_keyboard(record, field):
    if (_coerce_bool(record.get(field)) is not True
            or keyboard_status(record, field) in {"no", "optional", "conflict"}):
        return False
    evidence = record.get("evidence") or {}
    text = evidence.get(field) or ""
    if "弱证据" in text:
        return False
    if evidence.get(field + "_fact_url"):
        fact = bound_keyboard_fact(record)
        if (not fact or fact["page_url"] != evidence[field + "_fact_url"]
                or fact.get(field) is not True or fact["keyboard_text"] != evidence.get(field + "_fact")
                or keyboard_states(text)[field] != "unknown"):
            return False
        text = fact["keyboard_text"]
    elif field not in evidence:
        # A structured, explicit Boolean is accepted when no prose is supplied.
        return True
    return keyboard_states(text)[field] == "yes"


def meets_publish_requirements(record: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if record.get("crawl_warning"):
        reasons.append("unverified_detail")
    for field in ("numeric_keypad", "keyboard_backlight"):
        if not _confirmed_keyboard(record, field):
            reasons.append(field + "_not_confirmed")
    # Machinike 硬性字段：CPU 必须含具体型号（如 i9-13900HX，非家族词 i9）——
    # 用户要求"CPU 型号必须存在"；无具体型号的记录不发布
    if "Machinike" in atomic_sources(record):
        _cpu = str(record.get("cpu") or "")
        if not re.search(r"\d{3,5}", _cpu):
            reasons.append("machinike_cpu_model_missing")
    # 小屏数字键盘存疑规则：≤15.5 寸 + 数字键盘 = 可疑组合（14寸空间难有独立数字键盘）。
    # 用户铁律：必须找品牌官网解析验证（official_verified=True）才发布——多源交叉也豁免不了；
    # 未验证的此类条目一律拒绝（供监控/异步官网验证回填）
    _scr = record.get("screen_size")
    if (
        _scr is not None
        and float(_scr) <= 15.5
        and _coerce_bool(record.get("numeric_keypad")) is True
        and not verified_keypad(record)
    ):
        reasons.append("small_screen_numpad_needs_official_verification")
    voltage = _record_cpu_voltage(record)
    if voltage == "desktop_performance":
        if not _desktop_cpu_has_portable_product_form(record):
            reasons.append("desktop_cpu_product_form_not_confirmed")
    elif voltage not in {"standard_performance", "high_performance"}:
        reasons.append(f"cpu_voltage_not_allowed:{voltage}")
    reasons.extend(blocked_hardware_reasons(record))
    return not reasons, reasons


def _quality(value: Any) -> int:
    if value is None or value == "" or value == []:
        return 0
    if isinstance(value, bool):
        return 4
    if isinstance(value, (int, float)):
        return 3
    if isinstance(value, list):
        return min(5, len(value) + 1)
    return min(10, len(str(value)))


def _merged_bool(records: list[dict[str, Any]], field: str) -> bool | None:
    if any(_coerce_bool(row.get(field)) is False for row in records):
        return False
    if any(keyboard_status(row, field) in {"conflict", "optional", "no"} for row in records):
        return None
    return True if any(_confirmed_keyboard(row, field) for row in records) else None


def merge_group(records: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(records, key=lambda item: (-len(atomic_sources(item)), -len(item),
                                               str(item.get("source_url") or ""), str(item.get("title") or "")))
    merged = deepcopy(ordered[0])
    clean_catalog_fields(merged)
    protected = {
        # Keep the primary product description bound to its native link and ID.
        "title", "model", "model_identity", "source_product_id", "source_category", "spec_url",
        "source",
        "atomic_source_names",
        "price", "price_url", "price_checked_at", "historical_price",
        "source_url",
        "source_urls",
        "source_rank",
        "source_ranks", "fetched_at", "checkpoint", "evidence", "native_recheck", "superseded_gpu_reports",
        "manufacturer_evidence", "conflict_kinds", "comparison_notes", "field_history", "archive_evidence", "core_sources",
        "numeric_keypad",
        "keyboard_backlight", "field_evidence", "offers", "conflicts", "official_verified",
        "keyboard_fact_sources", "official_keypad", "dedicated_gpu_state", "keyboard_states",
    }
    for record in ordered[1:]:
        for key, value in record.items():
            if key not in protected and _quality(value) > _quality(merged.get(key)):
                # CPU 家族前缀优先：R9-9850HX 比 9850HX 信息更完整；
                # 两边前缀状态相同或新值无前缀时不覆盖
                if key == "cpu" and isinstance(value, str) and isinstance(merged.get("cpu"), str):
                    _has_pref = bool(re.match(r"^[A-Za-z]+[- ]\d", str(value)))
                    _cur_pref = bool(re.match(r"^[A-Za-z]+[- ]\d", str(merged.get("cpu") or "")))
                    if _has_pref == _cur_pref or not _has_pref:
                        continue
                merged[key] = deepcopy(value)

    sources = sorted({source for record in records for source in atomic_sources(record)})
    # 键盘未验证标注：某源记录 numeric_keypad 缺失（None）但组内其它源有证据。
    # 前端显示 "PConline(未验证键盘)"；若该源自身有键盘证据则不标注。
    # 方案语义：仅标注 PConline（该源键盘项缺失但其它配置已匹配）。
    # 若 PConline 自身记录有键盘证据（数字键盘/小键盘字样）则不标注。
    if "PConline" in sources:
        pcl_records = [r for r in records if "PConline" in atomic_sources(r)]
        if pcl_records and all(
            _coerce_bool(r.get("numeric_keypad")) is None
            for r in pcl_records
        ):
            merged["keyboard_unverified_sources"] = ["PConline"]
    source_urls: dict[str, str] = {}
    source_ranks: dict[str, int] = {}
    evidence: dict[str, Any] = {}
    for record in ordered:
        record_sources = atomic_sources(record)
        existing_urls = record.get("source_urls")
        if isinstance(existing_urls, dict):
            for source, value in existing_urls.items():
                canonical = normalize_source_name(source)
                if value and canonical not in source_urls:
                    source_urls[canonical] = str(value)
        existing_ranks = record.get("source_ranks")
        if isinstance(existing_ranks, dict):
            for source, value in existing_ranks.items():
                canonical = normalize_source_name(source)
                if isinstance(value, int):
                    source_ranks[canonical] = min(
                        value, source_ranks.get(canonical, value)
                    )
        url = record.get("source_url")
        rank = record.get("source_rank")
        # A previously merged row's top-level URL and best rank do not
        # identify each of its contributing providers.
        for source in record_sources if len(record_sources) == 1 else ():
            if url and source not in source_urls:
                source_urls[source] = str(url)
            if isinstance(rank, int):
                source_ranks[source] = min(rank, source_ranks.get(source, rank))
        if isinstance(record.get("evidence"), dict):
            for key, text in record["evidence"].items():
                # A second listing has its own field reports. Do not make its
                # parameter table look like the primary product's prose.
                if (not evidence.get(key) and (record is ordered[0]
                        or record.get("source_url") and record.get("source_url") == merged.get("source_url")
                        and record.get("fetched_at") == merged.get("fetched_at"))):
                    evidence[key] = text

    merged["numeric_keypad"] = _merged_bool(records, "numeric_keypad")
    merged["keyboard_backlight"] = _merged_bool(records, "keyboard_backlight")
    merged["keyboard_states"] = {}
    for field in KEYBOARD:
        states = {keyboard_status(row, field) for row in records} - {"unknown"}
        merged["keyboard_states"][field] = "conflict" if len(states) > 1 else next(iter(states), "unknown")
    merged["atomic_source_names"] = sources
    merged["source"] = "+".join(sources)
    merged["source_count"] = len(sources)
    # Carry the amount and the exact page that supplied it together.
    offers = [r for r in records if isinstance(r.get("price"), (float, int)) and r["price"] > 0]
    if offers:
        best = max(offers, key=lambda r: r.get("price_checked_at") or r.get("fetched_at") or "")
        merged["price"] = best["price"]
        merged["price_url"] = best.get("price_url") or best.get("source_url")
        merged["price_checked_at"] = best.get("price_checked_at") or best.get("fetched_at")
    merged["source_urls"] = source_urls
    merged["source_ranks"] = source_ranks
    merged["source_rank"] = min(source_ranks.values()) if source_ranks else None
    # Preserve the actual positive observation when another source lacks specs.
    for field in KEYBOARD:
        if merged[field] is True:
            for row in records:
                text = (row.get("evidence") or {}).get(field)
                if text and _confirmed_keyboard(row, field) and not row["evidence"].get(field + "_fact_url"):
                    for suffix in ("_fact", "_fact_url", "_checked_at"):
                        evidence.pop(field + suffix, None)
                    evidence[field] = text
                    break
    merged["evidence"] = evidence
    merged["brand"] = normalize_brand(merged.get("brand"), str(merged.get("title", "")))
    merged["cpu"] = extract_cpu_model(merged.get("cpu"))
    # CPU 家族前缀补全（全局）：纯数字 CPU（12450H/9850HX）时从标题家族词补前缀
    # （i5-12450H / R9-9850HX）——用户要求 CPU 必须带 i/R/U 家族
    _cpu_v2 = str(merged.get("cpu") or "")
    if re.match(r"^\d{4,5}[A-Za-z]*$", _cpu_v2.strip()):
        _title2 = str(merged.get("title") or "")
        _fm2 = re.search(r"(?<![A-Za-z0-9])(R[579]|i[3579]|U[3579]|Ultra\s?[579])(?![A-Za-z0-9])", _title2)
        if _fm2:
            _fam2 = _fm2.group(1).replace(" ", "")
            merged["cpu"] = f"{_fam2}-{_cpu_v2.strip()}"
    merged["cpu_voltage_type"] = _record_cpu_voltage(merged)
    merged["identity_key"] = build_identity_key(merged)
    merged = recheck_keyboard(merged)
    set_series(merged)
    collect_reports(merged, ordered)
    return merged


def disputed_identity(row):
    """A disputed card can only represent the same native observation on replay."""
    if not (row.get("gpu_conflict") or row.get("configuration_ambiguous")) and len(gpu_readings(row)) < 2:
        return None
    return (tuple(atomic_sources(row)), row.get("source_product_id"), row.get("source_url"),
            row.get("title"), row.get("gpu"), str((row.get("evidence") or {}).get("gpu") or ""))


def configuration_signature(row):
    return (build_identity_key(row), disputed_identity(row), gpu_signature(row), tuple(sorted(gpu_readings(row))),
            row.get("dedicated_gpu"), row.get("memory_gb"), row.get("storage_gb"),
            row.get("screen_size"), normalize_resolution(row.get("resolution")), row.get("refresh_rate"))


def _cfg_compatible(a: Any, b: Any) -> bool:
    """只允许缺失或等值，容量和屏幕参数不做相似度合并。"""
    if a is None or b is None:
        return True
    try:
        na, nb = float(a), float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)
    return na == nb


def compatible_sku(left, right):
    if left is right:
        return True
    if cpu_edition_conflict(left, right):
        return False
    if disputed_identity(left) or disputed_identity(right):
        return bool(left.get("source_url") or left.get("source_product_id")) and (
            configuration_signature(left) == configuration_signature(right))
    if any(not _cfg_compatible(left.get(k), right.get(k)) for k in ("memory_gb", "storage_gb")):
        return False
    if any(not _cfg_compatible(left.get(k), right.get(k)) for k in ("screen_size", "refresh_rate")):
        return False
    if (left.get("resolution") and right.get("resolution")
            and normalize_resolution(left["resolution"]) != normalize_resolution(right["resolution"])):
        return False
    flags = {_coerce_bool(r.get("dedicated_gpu")) for r in (left, right)}
    if True in flags and False in flags:
        return False
    # A disagreement about a GPU model is a different variant, not a
    # longer or shorter marketing description of the primary listing.
    signatures = [gpu_signature(row) for row in (left, right)]
    if any(s and s.startswith("raw:") for s in signatures):
        return signatures[0] == signatures[1] and (left is right or bool(
            left.get("source_url") and left["source_url"] == right.get("source_url")
            and atomic_sources(left) == atomic_sources(right) and left.get("title") == right.get("title")))
    if all(signatures) and signatures[0] != signatures[1]:
        return False
    cards = [gpu_readings(row) for row in (left, right)]
    if all(cards):
        return cards[0] == cards[1]
    return True


def merge_records(
    records: Iterable[dict[str, Any]], *, publish_only: bool = True
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    # Product IDs are local evidence. Never combine different CPU models or
    # transfer keyboard facts between conflicting hardware configurations.
    buckets = {}
    rejected = []
    for raw in records:
        if raw.get("crawl_warning"):
            rejected.append({"title": raw.get("title"), "reasons": ["unverified_detail"],
                             "atomic_source_names": atomic_sources(raw)})
            continue
        record = recheck_keyboard(clean_catalog_fields(deepcopy(raw)))
        record["atomic_source_names"] = atomic_sources(record)
        buckets.setdefault(build_identity_key(record), []).append(record)
    final_groups = []
    for bucket in buckets.values():
        # Discover competing versions before assigning sparse records. A row
        # compatible with both 165 Hz and 240 Hz cannot vote for either one.
        peers = [{i} for i in range(len(bucket))]
        for i, row in enumerate(bucket):
            for j in range(i):
                if compatible_sku(row, bucket[j]):
                    peers[i].add(j)
                    peers[j].add(i)
        grouped = {}
        for i, row in enumerate(bucket):
            neighbors = peers[i]
            ambiguous = any(not neighbors <= peers[j] for j in neighbors)
            # A non-clique may contain many incompatible sparse records with
            # the same blank fields. Never share an observation across them.
            if ambiguous:
                row["configuration_ambiguous"] = True
                final_groups.append([row])
                continue
            key = frozenset(neighbors)
            grouped.setdefault(key, []).append(row)
        final_groups.extend(grouped.values())

    accepted: list[dict[str, Any]] = []
    for group in final_groups:
        merged = merge_group(group)
        allowed, reasons = meets_publish_requirements(merged)
        if allowed or not publish_only:
            merged["publish_eligible"] = allowed
            if reasons:
                merged["rejection_reasons"] = reasons
            accepted.append(merged)
        else:
            rejected.append(
                {
                    "identity_key": merged["identity_key"],
                    "title": merged.get("title"),
                    "atomic_source_names": merged["atomic_source_names"],
                    "reasons": reasons,
                    "conflicts": merged.get("conflicts", {}),
                    "field_evidence": merged.get("field_evidence", {}),
                }
            )

    accepted.sort(
        key=lambda item: (
            -(item.get("source_count") or 0),
            item.get("source_rank") if isinstance(item.get("source_rank"), int) else 10**9,
            str(item.get("title", "")),
        )
    )
    return accepted, rejected


def revalidate_payload(payload, *, verified_batch=None, archive_bytes=None):
    """Migrate old, derived admissions without losing the original source snapshot."""
    if payload.get("count", len(payload["items"])) != len(payload["items"]):
        raise ValueError("baseline count mismatch")
    kept, rejected = [], []
    archive = index_snapshot(archive_bytes) if archive_bytes is not None else (checkpoint() if payload.get("aws") else {})
    if payload.get("aws") and not archive and any(i.get("checkpoint")==HISTORY for i in payload["items"]):
        raise ValueError("archived catalogue requires the verified ZOL snapshot")
    registered = Counter(i.get("source_urls", {}).get("ZOL") for i in payload["items"])
    primary = Counter(i.get("source_url") for i in payload["items"])
    for original in payload["items"]:
        row = deepcopy(original)
        url = row.get("source_url")
        restored = (repair_observation(row, archive, url not in registered and primary[url] == 1)
                    if payload.get("aws") else [])
        row = recheck_keyboard(row)
        detach_disproved_link(row)
        allowed, reasons = meets_publish_requirements(row)
        if not allowed:
            rejected.append({"identity_key": original.get("identity_key"),
                             "source_url": original.get("source_url"), "reasons": reasons,
                             **({"native_recheck":row["native_recheck"]} if restored else {})})
            continue
        set_series(row)
        row["identity_key"] = build_identity_key(row)
        collect_reports(row, [deepcopy(row)])
        enrich_item(row)
        if archive and primary[url] == registered[url] == 1:
            restore_core(row, archive)
        kept.append(row)
    if payload["items"] and not kept:
        raise ValueError("revalidation would empty the published catalogue")
    current = {**payload, "items": kept, "count": len(kept)}
    if rejected:
        current["sources"] = sorted({s for row in kept for s in atomic_sources(row)})
        current["pipeline"] = {**payload.get("pipeline", {}), "baseline_recheck": {
            "examined": len(payload["items"]), "eligible": len(kept), "quarantined": len(rejected)}}
        if "gap" in current["pipeline"]:
            current["pipeline"]["previous_gap"] = current["pipeline"].pop("gap")
    if (current.get("aws") or {}).get("kind") == "gap":
        # Late import: the gap matcher itself uses the SKU functions above.
        if __package__:
            from .gap_evidence import correct_reviewed_owner
        else:
            from gap_evidence import correct_reviewed_owner
        correct_reviewed_owner(current, verified_batch)
    return current, rejected


def build_payload(items: list[dict[str, Any]], rejected: list[dict[str, Any]]) -> dict[str, Any]:
    sources = sorted({source for item in items for source in atomic_sources(item)})
    return {
        "schema_version": 1,
        "generated_at": utc_now(),
        "count": len(items),
        "sources": sources,
        "items": items,
        "pipeline": {
            "rejected_count": len(rejected),
            "requirements": {
                "numeric_keypad": True,
                "keyboard_backlight": True,
                "cpu_voltage_types": [
                    "standard_performance",
                    "high_performance",
                    "desktop_performance",
                ],
                "desktop_cpu_exception": "portable_product_form_evidence_required",
                "hardware_blocklist_ids": [
                    entry["id"] for entry in load_hardware_blocklist().get("entries", [])
                ],
            },
        },
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("inputs", nargs="+", help="crawler JSON files")
    parser.add_argument("--output", required=True)
    parser.add_argument("--rejected-output")
    parser.add_argument("--min-source-records", type=int, default=50)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    records: list[dict[str, Any]] = []
    for index, input_path in enumerate(args.inputs):
        source_records = load_records(input_path)
        if not source_records:
            continue  # 补充源（如 Machinike）无数据时容忍，不阻断 merge
        # 主源（前 3 个）用全局阈值；补充源（第 4+ 个）用宽松阈值（Machinike 仅 ~30 条）
        min_rows = args.min_source_records if index < 3 else 5
        if len(source_records) < min_rows:
            print(
                f"refusing merge: {input_path} has {len(source_records)} rows; "
                f"minimum is {min_rows}",
                file=sys.stderr,
            )
            return 2
        records.extend(source_records)

    items, rejected = merge_records(records)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(build_payload(items, rejected), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if args.rejected_output:
        rejected_path = Path(args.rejected_output)
        rejected_path.parent.mkdir(parents=True, exist_ok=True)
        rejected_path.write_text(
            json.dumps(rejected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(f"merged {len(records)} raw rows into {len(items)} publishable rows; rejected {len(rejected)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
