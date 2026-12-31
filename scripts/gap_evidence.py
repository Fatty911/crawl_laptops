"""Enrich verified configurations without adding products or granting eligibility."""

from collections import Counter, defaultdict
import re
from urllib.parse import urlsplit
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path

if __package__:
    from .aws_batch import ENCODING, digest, series_members, valid_link
    from .evidence_checks import cpu_claim, cpu_edition_conflict, title_disagreements, title_capacities
    from .pc_series import valid_proof, valid_catalog
    from .catalog_evidence import exact_variant, gpu_model
    from .catalog_quality import KEYBOARD, add_observation, source_gpu_state, keyboard_status, time_key
    from .crawler_utils import normalize_resolution, parse_capacity_gb
    from .merge_data import BRAND_ALIASES, explicit_model_years, build_identity_key, canonical_cpu_identity, canonical_model_family, compatible_sku
else:
    from aws_batch import ENCODING, digest, series_members, valid_link
    from evidence_checks import cpu_claim, cpu_edition_conflict, title_disagreements, title_capacities
    from pc_series import valid_proof, valid_catalog
    from catalog_evidence import exact_variant, gpu_model
    from catalog_quality import KEYBOARD, add_observation, source_gpu_state, keyboard_status, time_key
    from crawler_utils import normalize_resolution, parse_capacity_gb
    from merge_data import BRAND_ALIASES, explicit_model_years, build_identity_key, canonical_cpu_identity, canonical_model_family, compatible_sku


def native_detail(source, row):
    """Prove that the product and detail URL refer to the same native item."""
    if (row.get("gap_target") is not True or row.get("crawl_warning") or row.get("cache_fallback")
            or not isinstance(row.get("title"), str) or not row["title"].strip()
            or row.get("source") != source or row.get("atomic_source_names") != [source]
            or not time_key(row.get("fetched_at"))):
        return False
    url, detail = row.get("source_url"), row.get("spec_url")
    key = row.get("source_product_id")
    if (not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", key)
            or not isinstance(url, str) or not isinstance(detail, str)
            or not valid_link(source, url) or not valid_link(source, detail)):
        return False
    if row.get("price") and (row.get("price_url", url) not in (url, detail)
                              or not time_key(row.get("price_checked_at"))):
        return False
    path, spec = urlsplit(url).path, urlsplit(detail).path
    if source == "PConline":
        raw = row.get("evidence") or {}
        # The crawler's provisional title_fields output is not an observed
        # detail, even when a URL was filled in before a failed page parse.
        if (raw.get("cpu") == row["title"] and raw.get("gpu") in (None, "", row["title"], row.get("gpu"))
                and not row.get("resolution") and not row.get("refresh_rate")):
            return False
        return (bool(re.fullmatch(rf"https://product\.pconline\.com\.cn/notebook/[\w-]+/{key}\.html", url, re.ASCII))
                and detail == url[:-5] + "_detail.html")
    if source == "ZOL":
        return path == f"/notebook/index{key}.shtml" and spec == f"/{(int(key) + 999) // 1000}/{key}/param.shtml"
    return source == "JD" and spec == path == f"/{key}.html"


def _title_agrees(row, *, complete=False):
    """Use a native title only to check, never to replace, the detail readings."""
    title = row.get("title") or ""

    def cpu_text(value):
        text = re.sub(r"(?<![A-Za-z0-9])U([3579])(?=[ -]*\d{3}H)", r"Ultra\1", str(value or ""), flags=re.I)
        return re.sub(r"(Ultra\s*[3579])\s+Processor\s+(?=\d{3}H)", r"\1 ", text, flags=re.I)

    cpu = canonical_cpu_identity({"cpu": cpu_text(row.get("cpu"))})
    title_cpu = canonical_cpu_identity({"title": cpu_text(title)})
    raw = (row.get("evidence") or {}).get("cpu")
    observed_cpu = canonical_cpu_identity({"cpu": cpu_text(raw)}) if raw and raw != title else ""
    # Older parsers omitted the tier. Recover it only from an explicit
    # parameter reading with the exact same part and power suffix.
    if (re.fullmatch(r"\d{4,5}h[xks]?", cpu) and observed_cpu.endswith("-" + cpu)
            and re.fullmatch(r"(?:intel-i|amd-r)[3579]-\d{4,5}h[xks]?", observed_cpu)):
        cpu = observed_cpu
    if (not cpu or (title_cpu and title_cpu != cpu) or (observed_cpu and observed_cpu != cpu)
            or title_disagreements(row)):
        return False
    capacities = title_capacities(title)
    if capacities and capacities != (row.get("memory_gb"), row.get("storage_gb")):
        return False
    if not complete:
        return True
    family = canonical_model_family({"title": title, "source": "PConline", "brand": row.get("brand")})
    return (bool(family) and family == canonical_model_family(row)
            and cpu == title_cpu and capacities is not None
            and (not row.get("dedicated_gpu") or gpu_model(title) == gpu_model(row.get("gpu"))))


def _qualified_identities(row):
    """Project only explicit information from the native model and its parameter table."""
    details = row.get("evidence") or {}
    title = row["title"]
    alias = details.get("pc_model")
    if (not isinstance(alias, str) or not alias or not title.endswith(alias)
            or not all(details.get(k) for k in ("cpu", "memory_gb", "storage_gb", "gpu"))
            or details["cpu"] == title or details["gpu"] == title
            or not _title_agrees(row, complete=True)
            or any(parse_capacity_gb(details[k]) != row[k] for k in ("memory_gb", "storage_gb"))):
        return
    base = re.split(r"[（(]", title, maxsplit=1)[0].strip()
    launch = re.fullmatch(r"(20[12]\d)年(?:\s*[,，]?\s*(?:0?[1-9]|1[0-2])月)?",
                          str(details.get("pc_year") or ""))
    if not launch:
        return
    year = launch[1]
    years = re.findall(r"(?<!\d)20[12]\d(?!\d)", explicit_model_years(title))
    if not years:
        yield dict(row, model_identity=base + " " + year)
    elif years != [year]:
        return
    # Only commute the adjacent edition and year, never erase either token.
    if base.endswith(year) and base[:-4].rstrip().endswith("至尊版"):
        stem = base[:-4].rstrip()[:-3].strip()
        if stem and not re.search(r"20[12]\d", stem):
            yield dict(row, model_identity=f"{stem} {year}至尊版")
    # A literal size inside the specification suffix can be part of the
    # model at the other provider. A bare number cannot be inferred as inches.
    sizes = re.findall(r"(?<![\d.])(\d{2}(?:\.\d+)?)\s*英寸", alias)
    if (len(sizes) == 1 and 10 <= float(sizes[0]) <= 20 and float(sizes[0]) == row.get("screen_size")
            and "英寸" not in base and re.search(r"[（(].*英寸.*[）)]", alias)):
        yield dict(row, model_identity=base + " " + sizes[0] + "英寸")


def _brand_pair(row):
    """Index literal families, with or without an English alias before the Chinese brand."""
    brand = row.get("brand")
    title = row.get("title") or ""
    if (not isinstance(brand, str) or not re.fullmatch(r"[\u4e00-\u9fff]+", brand)
            or not isinstance(title, str) or row.get("model_identity") or row.get("model") not in (None, title)):
        return None
    base = re.split(r"[（(]", title)[0].strip()
    head, sep, body = base.partition(brand)
    alias = head.strip().lower()
    if not sep or (alias and (not alias.isascii() or BRAND_ALIASES.get(alias) != brand)):
        return None
    stem = re.sub(r"[\s·]", "", body).casefold()
    if not stem or brand in stem or re.search(r"[/|+]", stem):
        return None
    return (brand, stem), bool(alias)


def _parallel_title(row, item):
    """A strict secondary comparison, never an alternate identity for merging."""
    a, b = _brand_pair(row), _brand_pair(item)
    if (not a or not b or a[0] != b[0] or a[1] == b[1] or "series_proof" in row
            or "ZOL" not in item.get("atomic_source_names", ())
            or item.get("source_urls", {}).get("ZOL") != item.get("source_url")
            or not re.fullmatch(r"https://detail\.zol\.com\.cn/notebook/index[1-9]\d*\.shtml",
                                item.get("source_url") or "")):
        return False
    details = row.get("evidence") or {}
    model = details.get("pc_model")
    if (not isinstance(model, str) or not model or not row["title"].endswith(model)
            or re.sub(r"[\s·]", "", re.split(r"[（(]", model)[0]).casefold() != a[0][1]
            or any(not row.get(k) or row[k] != item.get(k) for k in
                   ("screen_size", "refresh_rate", "memory_gb", "storage_gb"))
            or any(parse_capacity_gb(details.get(k)) != row[k] for k in ("memory_gb", "storage_gb"))
            or not re.fullmatch(r"\d{3,5}×\d{3,5}", normalize_resolution(row.get("resolution")) or "")
            or normalize_resolution(row["resolution"]) != normalize_resolution(item.get("resolution"))):
        return False
    launch = re.match(r"(20[12]\d)年", str(details.get("pc_year") or ""))
    years = re.findall(r"(?<!\d)20[12]\d(?!\d)", re.split(r"[（(]", row["title"])[0])
    if years and (not launch or years != [launch[1]]):
        return False
    # Do not lose colour, bundle, generation or other qualifiers in parentheses.
    for record in (row, item):
        raw = record.get("evidence") or {}
        title = record["title"]
        suffix = re.fullmatch(
            r"[^()（）]+[（(]((?:酷睿)?(?:Ultra|U|i|R|锐龙)\s*[3579][ -]*\d{3,5}H[XSK]?(?: Plus)?)"
            r"/\d+GB/\d+[GT]B/(?:RTX|GTX)\s*\d{4}(?:\s*Ti)?(?:/\d(?:\.\d)?K)?(?:/\d+Hz)?[）)]", title, re.I)
        if (not suffix or not _title_agrees(record, complete=True) or record.get("gpu_conflict")
                or record.get("dedicated_gpu") is not True or record.get("conflicts")
                or any(not isinstance(raw.get(k), str) or not raw[k] or raw[k] == title for k in ("cpu", "gpu"))
                or cpu_claim(raw["cpu"]) != cpu_claim(suffix[1]) or not cpu_claim(suffix[1])
                or gpu_model(raw["gpu"]) != gpu_model(title)
                or re.search(r"选配|可选|或|[/|]", raw["cpu"] + raw["gpu"])):
            return False
    # Only the comparison copy gets the other spelling, after checking both families.
    return same_configuration(row, item, matched_family=re.split(r"[（(]", item["title"])[0].strip())


def _year_key(row):
    """Additional lookup only. Keep the published identity and every non-year token."""
    title = row.get("title") or ""
    if not row.get("brand") or row.get("model_identity") or row.get("model") not in (None,title):
        return None
    head = re.split(r"[（(]",title)[0].strip()
    dated = explicit_model_years(head)
    years = re.findall(r"(?<!\d)20[12]\d(?!\d)",dated)
    if len(years)!=1 or not re.search(r"[A-Za-z\u4e00-\u9fff]",dated.replace(years[0],"")):
        return None
    return ("year",row["brand"],re.sub(r"\s+","",dated).casefold(),years[0])


def _dated_match(row, item, year):
    left,right = [re.split(r"[（(]",r["title"])[0].strip() for r in (row,item)]
    if left==right or all(explicit_model_years(v)==v for v in (left,right)):
        return False
    launch = str((row.get("evidence") or {}).get("pc_year") or "")
    if (not re.fullmatch(year+r"年(?:\s*[,，]?\s*(?:0?[1-9]|1[0-2])月)?",launch)
            or not _complete_peer(row,item) or item.get("conflicts")
            or not cpu_claim(row["title"]) or cpu_claim(row["title"]) != cpu_claim(item["title"])
            or cpu_claim(row["title"]) != cpu_claim(row["evidence"]["cpu"])):
        return False
    # Don't discard an edition or finish hidden in a parenthesized title.
    tail = lambda v: re.sub(r"\s+","",v.split("(",1)[-1]).casefold()
    if "(" not in row["title"] or "(" not in item["title"] or tail(row["title"])!=tail(item["title"]):
        return False
    return same_configuration(row,item,matched_family=right)


def _matching_items(row, by_identity):
    family = by_identity.get(build_identity_key(row), [])
    matches = [i for i in family if same_configuration(row, i)]
    if row.get("source") == "PConline":
        sub = re.match(r"^(?:联想|Lenovo)\s*(ThinkBook|ThinkPad)(?=\s|\d)",row["title"],re.I)
        if sub and row.get("brand") in ("联想","ThinkBook","ThinkPad") and not row.get("model_identity"):
            brand = "ThinkBook" if sub[1].lower()=="thinkbook" else "ThinkPad"
            name = brand + row["title"][sub.end():]
            projection = dict(row, brand=brand, model_identity=re.split(r"[（(]",name)[0].strip())
            for item in by_identity.get(build_identity_key(projection), []):
                if (item.get("brand")==brand and row["brand"] in ("联想",brand)
                        and urlsplit(row["source_url"]).path.split("/")[2] in {"lenovo",brand.lower()}
                        and re.sub(r"\s+","",name).casefold()==re.sub(r"\s+","",item["title"]).casefold()
                        and _complete_peer(row,item) and same_configuration(row,item,matched_family=projection["model_identity"],
                            matched_brand=brand) and all(other is not item for other in matches)):
                    matches.append(item)
        year_key = _year_key(row)
        if year_key:
            for item in by_identity.get(year_key, []):
                if _dated_match(row,item,year_key[-1]) and all(other is not item for other in matches):
                    matches.append(item)
        pair = _brand_pair(row)
        if pair:
            for item in by_identity.get(pair[0], []):
                if _parallel_title(row, item) and all(other is not item for other in matches):
                    matches.append(item)
        for qualified in _qualified_identities(row):
            dated = by_identity.get(build_identity_key(qualified), [])
            family = family or dated
            for item in dated:
                if (not all(row.get(k) and row[k] == item.get(k) for k in
                            ("screen_size", "refresh_rate", "memory_gb", "storage_gb"))
                        or not row.get("resolution")
                        or normalize_resolution(item.get("resolution")) != normalize_resolution(row["resolution"])):
                    continue
                if same_configuration(row,item,matched_family=qualified["model_identity"]) and all(other is not item for other in matches):
                    matches.append(item)
    return family, matches


def _series_agrees(row, item):
    """Require two titles, a direct product sheet and complete measurements."""
    if "catalog_proof" in row:
        if not valid_catalog(row):
            return False
    elif not valid_proof(row) or row.get("series_url") != row["series_proof"]["url"]:
        return False
    if row.get("price") and (row.get("price_url") != row["spec_url"]
                             or row.get("price_checked_at") != row.get("fetched_at")):
        return False
    evidence = row.get("evidence") or {}
    alias = evidence.get("pc_model") or ""
    title = "".join(row["detail_title"].split())
    if (not alias or not title.endswith("".join(alias.split()))
            or not _title_agrees(row, complete=True) or not _title_agrees(item, complete=True)
            or not evidence.get("cpu") or evidence["cpu"] == row["title"]
            or canonical_cpu_identity({"cpu": evidence["cpu"]}) != canonical_cpu_identity(row)
            or not evidence.get("gpu") or evidence["gpu"] == row["title"]
            or any(not row.get(k) or row[k] != item.get(k)
                   for k in ("memory_gb", "storage_gb", "refresh_rate", "screen_size"))
            or any(parse_capacity_gb(evidence.get(k)) != row[k] for k in ("memory_gb", "storage_gb"))
            or not row.get("resolution")
            or normalize_resolution(row["resolution"]) != normalize_resolution(item.get("resolution"))):
        return False
    if row.get("dedicated_gpu") is True:
        return bool(gpu_model(evidence["gpu"])) and gpu_model(evidence["gpu"]) == gpu_model(row["gpu"])
    return row.get("dedicated_gpu") is False and item.get("dedicated_gpu") is False


def same_configuration(row, item, *, matched_family=None, matched_brand=None):
    if ("series_proof" in row or "catalog_proof" in row) and not _series_agrees(row, item):
        return False
    if (item.get("configuration_ambiguous") or row.get("configuration_ambiguous")
            or cpu_edition_conflict(row, item)
            or any(source_gpu_state(record) in {"conflict", "optional"} for record in (row, item))
            or not compatible_sku(row, item)):
        return False
    if row.get("source") == "PConline" and not all(_title_agrees(r) for r in (row, item)):
        return False
    if any(keyboard_status(row, field) in {"no", "optional", "conflict"} for field in KEYBOARD):
        return False
    if any(row.get(k) and item.get(k) and row[k] != item[k]
           for k in ("screen_size", "refresh_rate")):
        return False
    resolution = normalize_resolution(row.get("resolution"))
    if resolution and item.get("resolution") and resolution != normalize_resolution(item["resolution"]):
        return False
    if matched_family:
        row = dict(row, model_identity=matched_family, brand=matched_brand or row.get("brand"))
    if exact_variant(row, item):
        gpu = gpu_model(row.get("gpu"))
        return (row.get("dedicated_gpu") is True and item.get("dedicated_gpu") is True
                and bool(gpu) and gpu == gpu_model(item.get("gpu")))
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


def same_listing(item, row, source):
    """Never refresh a reused product URL on a title change, even if the family matches."""
    if item.get("source_urls", {}).get(source) != row["source_url"]:
        return False
    record = item if item.get("source_url") == row["source_url"] else item.get("listing_evidence", {}).get(source, {})
    return (isinstance(record, dict) and bool(row.get("title")) and record.get("title") == row["title"]
            and record.get("source_product_id", row["source_product_id"]) == row["source_product_id"]
            and record.get("url", row["source_url"]) == row["source_url"]
            and record.get("source_url", row["source_url"]) == row["source_url"])


def _rebuildable(item, row):
    """Missing legacy title on an already linked secondary listing, never a URL change."""
    source = "PConline"
    old = item.get("listing_evidence", {}).get(source, {})
    links = item.get("source_urls", {})
    if (source not in item["atomic_source_names"] or links.get(source) != row["source_url"]
            or item.get("source_url") == row["source_url"]
            or not any(item.get("source_url") and item["source_url"] == links.get(peer)
                       for peer in item["atomic_source_names"] if peer != source)
            or not isinstance(old, dict) or old.get("title") or old.get("price")
            or any(old.get(k) not in (None, expected) for k, expected in (
                ("source_product_id", row["source_product_id"]), ("source_url", row["source_url"]),
                ("url", row["source_url"]), ("spec_url", row["spec_url"]), ("detail_url", row["spec_url"])))):
        return False
    if not all(_title_agrees(r, complete=True) for r in (row, item)):
        return False
    for key in ("screen_size", "refresh_rate", "memory_gb", "storage_gb"):
        if type(row.get(key)) not in (int, float) or not row[key] > 0 or row[key] != item.get(key):
            return False
    resolution = normalize_resolution(row.get("resolution"))
    if (not re.fullmatch(r"\d{3,5}×\d{3,5}", resolution)
            or resolution != normalize_resolution(item.get("resolution"))):
        return False
    # title_fields can populate CPU/GPU, RAM and disk even on an empty detail page.
    # Require an independent GPU reading and measurements unavailable in that fallback.
    evidence = row.get("evidence") or {}
    detail = evidence.get("gpu") or ""
    gpu = gpu_model(row.get("gpu"), integrated=True)
    return (bool(gpu) and isinstance(detail, str) and detail.strip() != row["title"].strip()
            and gpu == gpu_model(detail, integrated=True) == gpu_model(item.get("gpu"), integrated=True))


def _includes_fields(record, fields):
    return all(key in record and record[key] == value for key, value in fields.items())


def correct_reviewed_owner(payload, raw_batch=None):
    """Reconcile one reviewed bare legacy link. Never borrow its old rank or offer."""
    source = "PConline"
    proof = json.loads((Path(__file__).resolve().parents[1] / "config/pconline_ownership.json").read_bytes())
    origin = payload.get("aws") or {}
    if origin.get("kind") != "gap" or not _includes_fields(origin, proof["origin"]):
        return False
    row = proof["observed"]
    url, ev = row["source_url"], row["evidence"]
    if (not native_detail(source, row) or not _title_agrees(row, complete=True)
            or not ev.get("pc_model") or not row["title"].endswith(ev["pc_model"])
            or not gpu_model(ev.get("gpu")) or gpu_model(ev["gpu"]) != gpu_model(row["gpu"])
            or canonical_cpu_identity({"cpu": ev["cpu"]}) != canonical_cpu_identity(row)
            or any(parse_capacity_gb(ev[k]) != row[k] for k in ("memory_gb", "storage_gb"))
            or any(k in row for k in ("source_rank", "price", "price_url", *KEYBOARD))):
        raise ValueError("invalid reviewed ownership observation")

    items = payload["items"]
    owners = [i for i in items if i.get("source_urls", {}).get(source) == url]
    candidates = [i for i in items if exact_variant(row, i)]
    if len(owners) != 1 or len(candidates) != 1:
        return False
    owner, target = owners[0], candidates[0]
    for item, key in ((owner, "previous"), (target, "target")):
        if (not _includes_fields(item, proof[key])
                or item.get("source_urls", {}).get("ZOL") != item["source_url"]
                or item.get("configuration_ambiguous") or item.get("gpu_conflict")
                or not _title_agrees(item, complete=True) or not item.get("memory_gb")
                or any(not row.get(k) or item.get(k) != row[k] for k in
                       ("storage_gb", "screen_size", "resolution", "refresh_rate"))
                or gpu_model(item.get("gpu")) != gpu_model(row["gpu"])
                or build_identity_key(item) != build_identity_key(row)):
            return False
    if (owner is target or owner["memory_gb"] == row["memory_gb"]
            or not same_configuration(row, target)
            or set(owner["source_urls"]) != {source, "ZOL"} or set(target["source_urls"]) != {"ZOL"}
            or set(owner["atomic_source_names"]) != {source, "ZOL"}
            or set(target["atomic_source_names"]) != {"ZOL"}):
        return False
    old_ranks = owner.get("source_ranks", {})
    if (old_ranks.get(source) not in (None, old_ranks.get("ZOL"))
            or source in target.get("source_ranks", {})):
        return False
    for item in (owner, target):
        # Reject any independent PC report, offer, title, or unresolved reference.
        rest = {k: v for k, v in item.items() if k not in
                ("source", "source_urls", "source_ranks", "atomic_source_names")}
        if re.search(r"pconline", json.dumps(rest), re.I):
            return False

    # Only the hosted reprocessing path has the immutable batch. Require the
    # same measurements again before using an actual native price or ranking.
    if raw_batch is not None:
        matches = [r for r in raw_batch["sources"].get(source, []) if r.get("source_url") == url]
        if (digest(json.dumps(raw_batch, **ENCODING).encode()) != origin["sha256"]
                or raw_batch.get("period") != origin["period"] or raw_batch.get("commit") != origin["producer"]
                or raw_batch.get("kind") != "gap" or len(matches) != 1
                or not native_detail(source, matches[0])
                or not _includes_fields(matches[0], {k:v for k,v in row.items() if k != "evidence"})
                or not _includes_fields(matches[0]["evidence"], ev)):
            raise ValueError("reviewed listing differs from sealed observation")
        index = {build_identity_key(target): [target]}
        if any(candidate is not matches[0] and native_detail(source, candidate)
               and _matching_items(candidate, index)[1] for candidate in raw_batch["sources"][source]):
            raise ValueError("competing native listings for the reviewed configuration")
        observed = matches[0]
        if not same_configuration(observed, target):
            raise ValueError("conflicting native detail in the sealed batch")
        if (observed.get("price") and (observed.get("price_url") != row["spec_url"]
                or not 0 <= (datetime.fromisoformat(row["fetched_at"]) -
                             datetime.fromisoformat(observed["price_checked_at"])).total_seconds() < 60)):
            raise ValueError("price not bound to the checked detail")
        row = dict(row, **{k: observed[k] for k in ("source_rank", "price", "price_url", "price_checked_at")
                           if k in observed})

    left, right = deepcopy(owner), deepcopy(target)
    del left["source_urls"][source]
    left.get("source_ranks", {}).pop(source, None)
    left.update(source="ZOL", source_count=1, atomic_source_names=["ZOL"],
                source_rank=left.get("source_ranks", {}).get("ZOL"))
    # Reuse ordinary uniqueness and hardware checks on a private copy. The
    # original gap statistics and admission fields remain untouched.
    draft = dict(items=[left, right], sources=["ZOL"])
    stats = attach_links(draft, dict(period=origin["period"], sources={source:[row]}))
    if stats["added_links"] != {source:1} or right["source_urls"].get(source) != url:
        return False
    right["source_rank"] = min(right.get("source_ranks", {}).values(), default=None)
    owner.update(left)
    target.update(right)
    payload["pipeline"] = {**payload.get("pipeline", {}), "pc_ownership_correction": {
        "previous": owner["source_url"], "target": target["source_url"], "url": url,
        "checked_at": row["fetched_at"], "batch_sha256": origin["sha256"]}}
    return True


def _complete_peer(row, item):
    # The supplemental lane must never promote a title-only match or a spare series seed.
    raw = row.get("evidence") or {}
    return (not item.get("gpu_conflict") and all(_title_agrees(r, complete=True) for r in (row, item))
            and all(row.get(k) and row[k] == item.get(k)
                    for k in ("screen_size", "refresh_rate", "memory_gb", "storage_gb"))
            and re.fullmatch(r"\d{3,5}×\d{3,5}", normalize_resolution(row.get("resolution")) or "")
            and normalize_resolution(row["resolution"]) == normalize_resolution(item.get("resolution"))
            and raw.get("pc_model") and row["title"].endswith(raw["pc_model"])
            and all(raw.get(k) and raw[k] != row["title"] for k in ("cpu","gpu"))
            and all(parse_capacity_gb(raw.get(k)) == row[k] for k in ("memory_gb","storage_gb"))
            and canonical_cpu_identity({"cpu":raw["cpu"]}) == canonical_cpu_identity(row)
            and bool(gpu_model(raw["gpu"], integrated=True))
            and gpu_model(raw["gpu"], integrated=True) == gpu_model(item.get("gpu"), integrated=True))


def _diagnostics():
    return {"rows": 0, "detail_targets": 0, "detail_success": 0, "linked_mismatch": 0,
            "discarded": Counter(), "failures": Counter(), "rebuilt": 0, "added": 0,
            "refreshed": 0, "newer_quotes": 0}


def _detail_failure(row):
    if row.get("cache_fallback"):
        return "cached_detail"
    warning = str(row.get("crawl_warning") or "")
    # Only publish bounded reason codes; exceptions can contain private URLs.
    if re.fullmatch(r"detail_failed:(?:[A-Za-z]{1,24}(?:Error|Timeout)|Timeout|http_\d{3})"
                    r"|detail_(?:delisted|specs_unavailable|risk_verification|identity_mismatch)|ranking_only", warning):
        return warning
    return "other_warning" if warning else "invalid_native"


def attach_links(payload, batch, *, replay_brand_pairs=False, new_peers_only=False):
    items = payload["items"]
    by_identity = defaultdict(list)
    owners = defaultdict(list)
    for item in items:
        by_identity[build_identity_key(item)].append(item)
        year_key = _year_key(item)
        if year_key:
            by_identity[year_key].append(item)
        pair = _brand_pair(item)
        if pair:
            by_identity[pair[0]].append(item)
        for url in item.get("source_urls", {}).values():
            owners[url].append(item)
    before = sum(len(i["atomic_source_names"]) >= 2 for i in items)
    diagnostics = {}
    candidates = defaultdict(list)
    for source, rows in batch["sources"].items():
        report = diagnostics[source] = _diagnostics()
        if source == "PConline" and batch.get("kind") == "gap":
            variants = series_members(rows)
            report["ranking_rows"] = len(rows)
            report["series_details"] = sum("catalog_proof" not in r for r in variants)
            report["catalog_details"] = len(variants) - report["series_details"]
            for channel in ("pc_catalog_stats","pc_series_stats"):
                counts = next((r[channel] for r in rows if isinstance(r.get(channel),dict)),None)
                if counts is not None:
                    report[channel] = {k:counts[k] for k in ("pages","seeds","cards","families","series_seen","series_opened","candidates","attempted","verified")
                                       if type(counts.get(k)) is int and 0<=counts[k]<=10000}
            rows = [*rows, *variants]
        report["rows"] = len(rows)
        report["retried"] = sum(bool(row.get("detail_retry")) for row in rows)
        report["recovered"] = 0
        native_ids = Counter(str(row.get("source_product_id")) for row in rows)
        for row in rows:
            if row.get("series_probe") or row.get("gap_target") is not True:
                report["discarded"]["not_targeted"] += 1
                continue
            report["detail_targets"] += 1
            if not native_detail(source, row):
                report["failures"][_detail_failure(row)] += 1
                continue
            report["detail_success"] += 1
            report["recovered"] += int(bool(row.get("detail_retry")))
            if native_ids[row["source_product_id"]] > 1:
                report["discarded"]["duplicate_native_id"] += 1
                continue
            linked = owners.get(row["source_url"], [])
            family, matches = _matching_items(row, by_identity)
            if linked and ("series_proof" in row or "catalog_proof" in row):
                report["discarded"]["already_linked"] += 1
                continue
            if linked and not any(i is owner for i in matches for owner in linked):
                report["linked_mismatch"] += 1
            if len(matches) != 1:
                reason = "ambiguous_sku" if matches else ("configuration_mismatch" if family else "identity_missing")
                report["discarded"][reason] += 1
                continue
            candidates[source, id(matches[0])].append((source, matches[0], row, linked))

    # Determine owners on the unchanged catalogue. Distinct providers are independent.
    for group in candidates.values():
        if len(group) != 1:
            for source, *_ in group:
                diagnostics[source]["discarded"]["competing_observations"] += 1
            continue
        source, item, row, linked = group[0]
        report = diagnostics[source]
        previous = time_key(item.get("price_checked_at"))
        if linked and (len(linked) != 1 or linked[0] is not item):
            report["discarded"]["url_collision"] += 1
            continue
        if not linked and (source in item["atomic_source_names"] or source in item.get("source_urls", {})):
            report["discarded"]["different_url"] += 1
            continue
        if new_peers_only and (linked or source != "PConline" or not _complete_peer(row, item)):
            report["discarded"]["outside_supplement"] += 1
            continue
        if replay_brand_pairs and (linked or source != "PConline" or not _parallel_title(row, item)):
            report["discarded"]["outside_replay"] += 1
            continue
        if linked and same_listing(item, row, source):
            old = item.get("listing_evidence", {}).get(source, {})
            # Replaying a rebuilt record must not unlock its first unverified quote.
            rebuilt_at = time_key(old.get("rebuilt_at"))
            if time_key(row["fetched_at"]) <= rebuilt_at:
                report["discarded"]["unchanged"] += 1
                continue
            if rebuilt_at and time_key(row.get("price_checked_at")) <= rebuilt_at:
                row = {**row, "price": None}
            if add_observation(item, row, source):
                report["refreshed"] += 1
            else:
                report["discarded"]["unchanged"] += 1
        elif linked:
            if source != "PConline" or not _rebuildable(item, row):
                report["discarded"]["unverified_listing"] += 1
                continue
            evidence = item.setdefault("listing_evidence", {}).setdefault(source, {})
            evidence.update({key: row[key] for key in (
                "title", "source_product_id", "source_url", "spec_url", "fetched_at")})
            evidence["rebuilt_at"] = row["fetched_at"]
            add_observation(item, {key: value for key, value in row.items()
                                   if key not in (*KEYBOARD, "price", "price_url", "price_checked_at")}, source)
            report["rebuilt"] += 1
        else:
            item.setdefault("source_urls", {})[source] = row["source_url"]
            if type(row.get("source_rank")) is int and row["source_rank"] > 0:
                item.setdefault("source_ranks", {})[source] = row["source_rank"]
            item.setdefault("listing_evidence", {})[source] = {
                k: row[k] for k in ("title", "source_product_id", "source_url", "spec_url", "fetched_at",
                                   "detail_sha256", "detail_title", "series_proof", "catalog_proof") if k in row}
            if source == "PConline" and row.get("evidence", {}).get("pc_year"):
                item["listing_evidence"][source]["launch_date"] = row["evidence"]["pc_year"]
            item["atomic_source_names"] = sorted(set(item["atomic_source_names"]) | {source})
            item["source_count"] = len(item["atomic_source_names"])
            item["source"] = "+".join(item["atomic_source_names"])
            if row.get("numeric_keypad") is not True or row.get("keyboard_backlight") is not True:
                item["keyboard_unverified_sources"] = sorted(
                    set(item.get("keyboard_unverified_sources", [])) | {source})
            report["added"] += 1
            if "catalog_proof" in row:
                report["catalog_added"] = report.get("catalog_added", 0) + 1
            elif "series_proof" in row:
                report["series_added"] = report.get("series_added", 0) + 1
            add_observation(item, row, source)
        if time_key(item.get("price_checked_at")) > previous:
            report["newer_quotes"] += 1

    def totals(field):
        return {name: data[field] for name, data in diagnostics.items() if data[field]}

    payload["sources"] = sorted(set(payload["sources"]) | set(totals("added")))
    after = sum(len(i["atomic_source_names"]) >= 2 for i in items)
    stats = {"period": batch["period"], "total": len(items), "multi_before": before,
             "multi_after": after, "added_links": totals("added"), "refreshed": totals("refreshed"),
             "newer_quotes": totals("newer_quotes"), "rebuilt": totals("rebuilt"), "by_source": diagnostics}
    payload.setdefault("pipeline", {})["gap"] = stats
    return stats
