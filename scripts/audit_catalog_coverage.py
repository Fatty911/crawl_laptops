"""Audit a released catalogue without crawling or rewriting any product."""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import unicodedata
from typing import NamedTuple
from urllib.parse import unquote

if __package__:
    from .catalog_quality import HOST_SOURCE, IDENTIFIERS, KEYBOARD, SUPPLEMENT, owner, time_key
    from .merge_data import revalidate_payload
    from .privacy_gate import SECRETS
else:
    from catalog_quality import HOST_SOURCE, IDENTIFIERS, KEYBOARD, SUPPLEMENT, owner, time_key
    from merge_data import revalidate_payload
    from privacy_gate import SECRETS

ROOT = Path(__file__).resolve().parents[1]
FIELDS = IDENTIFIERS + KEYBOARD + SUPPLEMENT
KINDS = {"cross_source": "跨平台分歧", "within_source": "同一平台矛盾", "historical": "涉及历史记录",
         "uncertain": "口径待确认"}
MAKER = {"confirmed": "具体配置一致", "disagrees": "具体配置有分歧", "family_only": "仅系列",
         "ambiguous": "适用配置不明", "invalid": "证据不完整", "expired": "已过期", "none": "未核验"}
HOSTS = {
    "华硕": {"www.asus.com.cn"}, "ROG": {"www.asus.com.cn"}, "荣耀": {"www.honor.com"},
    "宏碁": {"www.acer.com.cn", "www.acer.com"}, "神舟": {"www.hasee.com","www.hasee.net"},
    "惠普": {"www.hpstore.cn"}, "机械革命": {"www.mechrevo.com", "mall.mechrevo.com"},
    "联想": {"psref.lenovo.com", "think.lenovo.com.cn", "www.lenovo.com.cn", "s.lenovo.com.cn",
           "mactivity.lenovo.com.cn", "mitem.lenovo.com.cn"},
}
SITES = set(HOST_SOURCE).union({"www.hpstore.cn"}, *HOSTS.values())
PRODUCTS = {
    "PConline": r"product\.pconline\.com\.cn/notebook/[\w-]+/\d+\.html",
    "ZOL": r"detail\.zol\.com\.cn/notebook/index\d+\.shtml",
    "JD": r"item\.jd\.com/\d+\.html", "Machinike": r"www\.machenike\.com/product/\d+\.html",
}
SENSITIVE = re.compile(r"(?i)://[^\s/]*@|(?:token|password|secret|auth|api[_-]?key|signature|cookie|session(?:[_-]?id)?|sid)\s*[=:]"
                       r"|bearer\s+\S+|[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+\.[a-z]+|(?:[A-Z]:[\\/]|/(?:home|root|Users)/)")


# Same public path grammar as publicHost in docs/app.js. Never forward arbitrary
# query parameters, encoded paths, userinfo, ports, fragments or dot segments.
PUBLIC_PATH = re.compile(r"https://([a-z0-9.-]+)(?:/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*)+/?")
ACER_PAGE = re.compile(r"https://(www\.acer\.com\.cn)/[a-z_]+\.html\?(?:parentid=[0-9]+|productid=[0-9a-f]{6})")
PRIVATE_PATH = re.compile(r"(?i)(?:^|[/_.-])(?:home|root|users|password|secret|auth|api[_-]?key|signature|cookie|"
                          r"session(?:[_-]?id)?|sid|token|bearer)(?:[/_.-]|$)|"
                          r"gh[pousr]_|github_pat_|glpat-|xox[baprs]-|AIza|[rs]k_live_|(?:AKIA|ASIA)[A-Z0-9]{16}|"
                          r"(?:^|[/_.-])sk-[a-z0-9_-]{20}")


def sensitive(value):
    return SENSITIVE.search(value) or any(pattern.search(value) for _, pattern in SECRETS)


def text(value):
    if isinstance(value, (list, tuple)):
        return " · ".join(map(text, value))
    if not isinstance(value, (str, float, int)):
        return ""
    s = str(value).strip()
    decoded = s
    for _ in range(3):
        if "://" in decoded or sensitive(decoded):
            return "已隐藏"
        plain = unquote(decoded)
        if plain == decoded:
            break
        decoded = plain
    else:
        return "已隐藏"
    return s


def cell(value):
    s = str(value) if value is not None else ""
    # Test the first visible character even after a BOM, zero-width mark or tab.
    head = re.sub(r"[\s\x00-\x1f\u200b-\u200f\ufeff]+", "", unicodedata.normalize("NFKC", s))
    return "'" + s if head.startswith(("=", "+", "-", "@")) or s.startswith(("\t", "\r", "\n")) else s


def public_url(value, hosts=SITES):
    if not isinstance(value, str) or len(value) > 1000:
        return ""
    match = PUBLIC_PATH.fullmatch(value) or ACER_PAGE.fullmatch(value)
    if not match or match[1] not in hosts or PRIVATE_PATH.search(value) or sensitive(value[8:]):
        return ""
    return value


def product(value, source=None):
    if public_url(value):
        for name, route in PRODUCTS.items():
            if source in (None, name) and re.fullmatch("https://" + route, value, re.ASCII | re.I):
                return value
    return ""


def links(row):
    result = {}
    for source in row.get("atomic_source_names", []):
        value = row.get("source_urls", {}).get(source) or row.get("source_url")
        if product(value, source):
            result[source] = value
    return result


def recent(row, now):
    for offer in row.get("offers") or [dict(kind="reference", price=row.get("price"),
                                            checked_at=row.get("price_checked_at"))]:
        checked = time_key(offer.get("checked_at"))
        if (offer.get("kind") in ("retail", "reference") and type(offer.get("price")) in (float, int)
                and offer["price"] > 0 and checked
                and timedelta() <= now - datetime.fromisoformat(checked) <= timedelta(days=30)):
            return True
    return False


def visible(row, defaults):
    def number(key):
        value = str(row.get(key)).strip()
        if key == "brightness":
            value = re.sub(r"\s*(?:nits?|尼特|cd/m[²2])$", "", value, flags=re.I)
        return float(value) if re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)", value) else None

    clean = (row.get("dedicated_gpu") is False and not row.get("gpu_conflict")
             and row.get("dedicated_gpu_state") not in ("optional", "conflict")
             and not {"gpu", "dedicated_gpu"}.intersection(row.get("conflicts", {})))
    return ((not defaults["hide_dedicated_gpu"] or clean)
            and (number("memory_gb") or 0) >= defaults["memory_min_gb"]
            and (number("storage_gb") or 0) >= defaults["storage_min_gb"]
            and (number("brightness") is None or number("brightness") >= defaults["brightness_min_nits"]))


def observation_time(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})",
            value):
        return ""
    return time_key(value)


def maker_status(fact, brand, now, row=None):
    if not fact:
        return "none"
    if not isinstance(fact, dict) or not isinstance(brand, str):
        return "invalid"
    hosts = HOSTS.get("联想" if brand in ("ThinkBook", "ThinkPad") else brand, set())
    if row is None or not isinstance(fact.get("binding"),str) or row.get("brand")!=brand:
        return "invalid"
    # Bind the report to this SKU, independently of its product's display name.
    fields = ("brand", "title", "source_url", "cpu", "gpu", "dedicated_gpu", "memory_gb", "storage_gb",
              "screen_size", "resolution", "refresh_rate")
    if fact["binding"] != sha256(json.dumps(
            [row.get(k) for k in fields], ensure_ascii=False).encode()).hexdigest():
        return "invalid"
    checked = observation_time(fact.get("checked_at"))
    url=fact.get("url")
    if (not public_url(url, hosts) or not checked
            or not all(isinstance(fact.get(k), str) and fact[k].strip() for k in ("model", "raw"))
            or not isinstance(fact.get("sha256"),str) or not re.fullmatch("[0-9a-fA-F]{64}",fact["sha256"])
            or fact.get("scope") not in ("series", "sku")
            or fact.get("status") not in ("confirmed", "disagrees", "family_only", "ambiguous")):
        return "invalid"
    age = now - datetime.fromisoformat(checked)
    if age < timedelta():
        return "invalid"
    if age > timedelta(days=90):
        return "expired"
    if fact["status"] == "ambiguous":
        return "ambiguous"
    if fact["scope"] == "series" or fact["status"] == "family_only":
        return "family_only"
    value = fact.get("value")
    return fact["status"] if type(value) in (str, int, float) and str(value).strip() else "invalid"


def sku_index(payload):
    items = payload["items"]
    if not isinstance(items, list) or payload.get("count", len(items)) != len(items):
        raise ValueError("catalogue row count mismatch")
    indexed = {}
    for row in items:
        # identity_key often denotes a family shared by several memory/GPU variants.
        key = product(row.get("source_url"))
        if not key or key in indexed:
            raise ValueError("missing or ambiguous primary product URL")
        indexed[key] = row
    return indexed


class Observation(NamedTuple):
    row: dict
    visible: bool
    fields: dict
    conflicts: dict
    kinds: dict
    urls: dict


def analyze(row, now):
    urls = links(row)
    conflicts = dict(row.get("conflicts", {}))
    if (row.get("gpu_conflict") or row.get("dedicated_gpu_state") == "conflict") and not (
            {"gpu", "dedicated_gpu"} & conflicts.keys()):
        conflicts["gpu"] = "显卡信息冲突"
    fields = {}
    for key in FIELDS:
        observations = row.get("field_evidence", {}).get(key, [])
        bound = {e["source"] for e in observations if e.get("source") and e["source"] == owner(e.get("url"))
                 and e.get("url") == urls.get(e["source"]) == row.get("source_urls", {}).get(e["source"])
                 and observation_time(e.get("checked_at"))}
        category = ("multi" if len(bound) > 1 else "single" if bound else "no_evidence" if not observations
                    else "historical" if all(e.get("source") == "历史合并记录" for e in observations) else "other")
        maker = row.get("manufacturer_evidence", {}).get(key, {})
        fields[key] = dict(missing=row.get(key) in (None, "", []), category=category, bound=sorted(bound),
                           official=maker_status(maker, row.get("brand"), now, row),
                           maker=maker if isinstance(maker, dict) else {},
                           note=row.get("comparison_notes", {}).get(key), observations=observations)
    kinds = {k: row.get("conflict_kinds", {}).get(k, "uncertain") for k in conflicts}
    kinds = {k: v if v in KINDS else "uncertain" for k, v in kinds.items()}
    issues = set(conflicts)
    if "gpu" in issues:
        issues.discard("dedicated_gpu")
    stats = dict(skus=1, single=int(len(urls) == 1), zol_only=int(set(urls) == {"ZOL"}),
                 multi=int(len(urls) > 1), unlinked=int(not urls), pconline=int("PConline" in urls),
                 verified=int(row.get("multi_verified") is True), recent=int(recent(row, now)),
                 conflicted=int(bool(issues)), issues=len(issues), conflict_keys=len(conflicts),
                 exact=int(any(v["official"] in ("confirmed", "disagrees") for v in fields.values())),
                 series=int(any(v["official"] == "family_only" for v in fields.values())),
                 official_keyboard=int(row.get("official_verified") is True or bool(row.get("keyboard_fact_sources"))),
                 missing_fields=sum(v["missing"] for v in fields.values()),
                 single_fields=sum(v["category"] == "single" for v in fields.values()),
                 multi_fields=sum(v["category"] == "multi" for v in fields.values()),
                 explained=sum(bool(v["note"]) for v in fields.values()))
    stats.update({kind: int(kind in kinds.values()) for kind in KINDS})
    stats["maker_none"] = int(not any(v["official"] != "none" for v in fields.values()))
    for status in MAKER.keys() - {"none"}:
        stats["maker_" + status] = int(any(v["official"] == status for v in fields.values()))
    return stats, fields, conflicts, kinds, urls


def inventory(payload, now, defaults):
    all_rows, default_rows = Counter(), Counter()
    brands, columns = defaultdict(Counter), defaultdict(Counter)
    records, evidence = {}, Counter()
    for url, row in sku_index(payload).items():
        stats, fields, conflicts, kinds, urls = analyze(row, now)
        show = visible(row, defaults)
        brand = text(row.get("brand")) or "未标明品牌"
        all_rows.update(stats)
        brands[brand].update(stats)
        if show:
            default_rows.update(stats)
            brands[brand].update({"default_skus": 1, "default_single": stats["single"]})
        else:
            default_rows.update(dict.fromkeys(stats, 0))
        records[url] = Observation(row, show, fields, conflicts, kinds, urls)
        for key, field in fields.items():
            category = field["category"]
            evidence[category] += 1
            counts = columns[key]
            counts[category] += 1
            counts["missing"] += field["missing"]
            counts["conflict"] += key in conflicts
            counts["explained"] += bool(field["note"])
            counts["manufacturer_" + field["official"]] += 1
            if key in kinds:
                counts["conflict_" + kinds[key]] += 1
    proof = (payload.get("pipeline") or {}).get("baseline_recheck") or {}
    logged = {k: proof[k] for k in ("examined", "eligible", "quarantined")
              if isinstance(proof, dict) and type(proof.get(k)) is int}
    return dict(all=all_rows, default=default_rows, brands=brands, fields=columns, field_sources=evidence,
                recorded_baseline_recheck=logged), records


def compare(baseline, previous, payload, current):
    # Replaying the baseline must not change the "before" measurement. A diff
    # alone cannot prove that an absent listing was withdrawn by the gate.
    checked, rejected = revalidate_payload(baseline)
    missing = previous.keys() - current.keys()
    proof = (payload.get("pipeline") or {}).get("baseline_recheck") or {}
    matched = (isinstance(proof, dict)
               and all(type(proof.get(k)) is int for k in ("examined","eligible","quarantined"))
               and proof.get("examined") == len(previous) and proof.get("eligible") == len(checked["items"])
               and proof.get("quarantined") == len(rejected)
               and all(r["source_url"] in missing for r in rejected))
    quarantine, replay_only = [], []
    for item in rejected:
        url = item["source_url"]
        entry = dict(source_url=url, title=text(previous[url].row.get("title")),
                     reasons=[text(k) for k in item["reasons"]], absent=url in missing)
        (quarantine if matched else replay_only).append(entry)
    confirmed = {r["source_url"] for r in quarantine}
    changes = {}
    for url in sorted(previous.keys() & current.keys()):
        before, after = previous[url], current[url]
        a, b = before.row, after.row
        changed = [k for k in (*FIELDS, "multi_verified", "price", "price_checked_at") if a.get(k) != b.get(k)]
        if before.urls != after.urls:
            changed.append("source_urls")
        if before.conflicts != after.conflicts or before.kinds != after.kinds:
            changed.append("conflicts")
        for field in ("field_evidence", "manufacturer_evidence", "comparison_notes", "native_recheck"):
            if (a.get(field) or {}) != (b.get(field) or {}):
                changed.append(field)
        if changed:
            changes[url] = changed
    return dict(added=sorted(current.keys() - previous.keys()), changed=changes,
                baseline_replay_eligible=len(checked["items"]), baseline_replay_ineligible=len(rejected),
                removed_unconfirmed=sorted(missing - confirmed), quarantined=quarantine,
                baseline_replay_only=replay_only, baseline_recheck_matches=matched)


SKU_HEADER = ["品牌", "商品标题", "主商品网址", "变更", "默认命中", "商品链接数", "ZOL", "太平洋", "京东", "机械师",
              "核心参数互证", "近30天报价", "待核类型", "待核字段", "已解释字段", "缺失值", "单平台字段",
              "多平台字段", "厂商已核对字段", "系列参考字段", "档案复查字段"]
FIELD_HEADER = ["品牌", "商品标题", "主商品网址", "字段", "当前值", "原值", "缺失值", "独立平台数", "可追溯平台",
                "证据归类", "待核类型", "待核原因", "口径说明", "来源", "商品链接", "采集时间", "读数", "来源原文",
                "厂商状态", "适用范围", "官网型号", "官网读数", "官网原文", "官网链接", "官网采集时间", "网页摘要", "核验说明", "官网目录", "官网商店"]
BRAND_HEADER = {
    "skus":"配置数", "single":"单源配置", "zol_only":"仅ZOL", "multi":"多源链接", "verified":"核心参数互证",
    "conflicted":"待核配置", "issues":"去重分歧项", **KINDS, "exact":"厂商精确核对", "series":"有系列参考",
    "single_fields":"单平台字段", "multi_fields":"多平台字段", "missing_fields":"缺失字段",
    "default_skus":"默认命中", "default_single":"默认单源", "recent":"近30天报价",
}
CATEGORIES = {"single":"单平台", "multi":"多平台", "no_evidence":"无字段记录",
              "historical":"历史合并", "other":"无可追溯平台"}


def export_rows(records, previous, changes, now, sku, details):
    sku.writerow(SKU_HEADER)
    details.writerow(FIELD_HEADER)
    for url, (item, show, fields, conflicts, kinds, urls) in records.items():
        identity = [text(item.get("brand")), text(item.get("title")), url]
        change = ("新增" if url in changes.get("added", ()) else text(changes.get("changed", {}).get(url)))

        def names(test):
            return "、".join(k for k, v in fields.items() if test(v))

        sku.writerow(map(cell, [*identity, change, int(show), len(urls), *[urls.get(s) for s in
                                  ("ZOL", "PConline", "JD", "Machinike")], int(item.get("multi_verified") is True),
                                 int(recent(item, now)), "、".join(KINDS[k] for k in KINDS if k in kinds.values()),
                                 text(sorted(conflicts)), names(lambda f:f["note"]), names(lambda f:f["missing"]),
                                 names(lambda f:f["category"] == "single"), names(lambda f:f["category"] == "multi"),
                                 names(lambda f:f["official"] in ("confirmed", "disagrees")),
                                 names(lambda f:f["official"] == "family_only"),
                                 text(item.get("native_recheck", {}).get("fields"))]))
        old = previous[url].row if url in previous else {}
        for key in conflicts.keys() - fields.keys():
            # Scope errors (e.g. an ambiguous SKU) are not a measured specification.
            details.writerow(map(cell, [*identity, text(key), "", "", "", 0, "", "配置归属", KINDS[kinds[key]],
                                         text(conflicts[key]), *([""] * (len(FIELD_HEADER) - 12))]))
        for key, f in fields.items():
            obs, maker = f["observations"], f["maker"]

            def values(label):
                return "\n".join((public_url if label == "url" else text)(r.get(label)) or "—" for r in obs)

            details.writerow(map(cell, [*identity, key, text(item.get(key)), text(old.get(key)), int(f["missing"]),
                                         len(f["bound"]), text(f["bound"]), CATEGORIES[f["category"]],
                                         KINDS.get(kinds.get(key), ""), text(conflicts.get(key)), text(f["note"]),
                                         *[values(k) for k in ("source","url","checked_at","value","raw")],
                                         MAKER[f["official"]], text(maker.get("scope")), text(maker.get("model")),
                                         text(maker.get("value")), text(maker.get("raw")), public_url(maker.get("url")),
                                         text(maker.get("checked_at")), text(maker.get("sha256")), text(maker.get("note")),
                                         public_url(maker.get("directory_url")), public_url(maker.get("shop_url"))]))


def load(path, now):
    raw = path.read_bytes()
    payload = json.loads(raw)
    config = path.with_name("filter_conditions.json")
    if not config.is_file():
        config = ROOT / "config/filter_conditions.json"
    defaults = json.loads(config.read_bytes())["defaults"]
    if type(defaults["hide_dedicated_gpu"]) is not bool or any(type(defaults[k]) not in (int, float) for k in
            ("memory_min_gb", "storage_min_gb", "brightness_min_nits")):
        raise ValueError("unsupported default filter settings")
    summary, records = inventory(payload, now, defaults)
    summary.update(sha256=sha256(raw).hexdigest(), defaults={k:defaults[k] for k in (
        "hide_dedicated_gpu", "memory_min_gb", "storage_min_gb", "brightness_min_nits")})
    return payload, summary, records


def audit(path, directory, baseline=None):
    now = datetime.now(timezone.utc)
    payload, current, records = load(path, now)
    report = {"as_of": now.isoformat(), "current": current, "policy": {
        "unit": "按主商品网址比较配置。按有效独立商品链接统计单源。字段按已绑定同一网址且有时间的不同平台计数。",
        "sources": "历史合并与官网资料不增计商品来源。多平台有读数不代表读数一致。空值与缺少证据分别统计。",
        "changes": "按原始发布版本计算前后变化。隔离还需基线重验原因、发布复验数量和新版缺失三项一致。",
        "conflicts": "每类按配置去重。issues 合并同一配置的显卡型号与独显标记。conflict_keys 保留原始个数。",
        "manufacturer": "仅90天内的具体配置官网记录可为精确核对，包含一致和分歧。系列资料单列。",
        "admission": "仅审计，不授予准入、不改值。基线按当前键盘、CPU 和整机规则重验，需有发布复验记录佐证隔离。"}}
    previous, changes = {}, {}
    if baseline:
        original, report["baseline"], previous = load(baseline, now)
        changes = report["changes"] = compare(original, previous, payload, records)

    directory = directory.resolve()
    if directory.is_relative_to((ROOT / "docs").resolve()) or "docs" in (s.casefold() for s in directory.parts):
        raise ValueError("private audit output must be outside docs")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name=="posix" and (directory.stat().st_uid!=os.geteuid() or directory.stat().st_mode & 0o077):
        raise ValueError("audit directory must be private and user-owned")
    paths = [directory / name for name in ("skus.csv", "fields.csv", "brands.csv", "summary.json")]
    if any(p.exists() or p.is_symlink() for p in paths):
        raise FileExistsError("choose a fresh private audit output directory")
    with (paths[0].open("x", encoding="utf-8-sig", newline="") as sku,
          paths[1].open("x", encoding="utf-8-sig", newline="") as details,
          paths[2].open("x", encoding="utf-8-sig", newline="") as brands):
        export_rows(records, previous, changes, now, csv.writer(sku), csv.writer(details))
        writer = csv.writer(brands)
        writer.writerow(["品牌", *BRAND_HEADER.values(),"本轮官网有效页","官网配置列","官网覆盖说明"])
        official = payload.get("pipeline",{}).get("manufacturer",{}).get("brands",{})
        for brand, values in sorted(current["brands"].items()):
            summary = official.get(brand,{})
            def count(name):
                v = summary.get(name)
                return v if type(v) is int and 0 <= v < 1000000 else ""
            writer.writerow([cell(brand), *(values[k] for k in BRAND_HEADER),
                             count("pages"), count("columns"),
                             cell(text(summary.get("reason")))])
    with paths[3].open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    report = audit(args.input, args.out_dir, args.baseline)
    print(json.dumps(report["current"]["all"], ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
