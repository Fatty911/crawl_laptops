"""Chinese ASUS notebook catalogue and aligned official tech-spec columns."""
import re
from urllib.parse import urljoin
from collections import Counter

ROOT = "https://www.asus.com.cn/laptops/"
SEEDS = {"华硕": [ROOT + path for path in ("for-gaming/tuf-gaming/", "for-home/all-series/",
                                         "for-creators/all-series/", "for-work/all-series/",
                                         "for-home/vivobook/")]}
_PRODUCT = re.compile(re.escape(ROOT) + r"for-(?:home|gaming|work|creators|students)/[a-z0-9-]+/[a-z0-9-]+/(?:techspec/)?")
_LABELS = {"型号":"model", "处理器":"cpu", "显卡":"gpu", "屏幕":"display", "显示屏":"display",
           "内存":"memory", "硬盘":"storage", "存储":"storage", "重量":"weight", "重量(约)":"weight",
           "重量（约）":"weight", "电池":"battery", "I/O 接口":"ports", "接口":"ports"}


def allowed(brand, url):
    return (brand == "华硕" and isinstance(url, str) and len(url) <= 340
            and (url in SEEDS[brand] or bool(_PRODUCT.fullmatch(url))))


def discover(brand, url, soup):
    if not allowed(brand, url) or soup is None:
        return []
    links = {}
    for a in soup.select("a[href]"):
        raw = a["href"]
        if not raw.startswith((ROOT, "/laptops/")):
            continue
        dest = urljoin(url, raw)
        if allowed(brand, dest) and _PRODUCT.fullmatch(dest):
            links[dest.removesuffix("techspec/")+"techspec/"] = a.get_text(" ", strip=True)[:96]
    # Category pages can hydrate their product cards from embedded JSON.
    # A URL here is only a discovery hint, never proof of a model or a value.
    for script in soup.select('script[type="application/json"]'):
        for link in re.findall(r'"(https://www\.asus\.com\.cn/laptops/[^"\s]{1,280}/)"', script.string or ""):
            if allowed(brand, link) and _PRODUCT.fullmatch(link):
                links.setdefault(link.removesuffix("techspec/")+"techspec/", "")
    return [(u,n) for u,n in links.items() if u != url]


def family_pages(items, year, slot=0):
    """Generate possible regional family URLs. Never infer product year from the slug."""
    scores = Counter()
    covered = set()
    for item in items:
        if item.get("brand") != "华硕" or "天选" not in item.get("title", ""):
            continue
        cpu = item.get("cpu") or ""
        size = item.get("screen_size")
        if type(size) not in (float, int) or not 13 <= size <= 19:
            continue
        vendor = ("a" if re.search("Ryzen|锐龙|R[3579]",cpu,re.I) else
                  "f" if re.search("Ultra|酷睿|i[3579]",cpu,re.I) else "")
        if not vendor:
            continue
        # Multiple generations can share one official page. Query by chassis
        # class and date, then verify only the literal Chinese names on the page.
        evidence = item.get("manufacturer_evidence") or {}
        covered.update(fact["url"] for fact in evidence.values() if fact.get("url"))
        priority = 1 if evidence else 6 if item.get("conflicts") else 3 if item.get("source_count") == 1 else 1
        family = f"asus-tuf-gaming-{vendor}{int(size)}"
        scores[family] += priority
    # Cover different chassis before trying other years of the same one.
    # Rotate the middle of the five-year window rather than repeatedly probing only the newest pages.
    candidates = []
    for step in range(5):
        delta = (slot + step + 2) % 5
        for family, _ in scores.most_common():
            candidates.append(ROOT + "for-gaming/tuf-gaming/" + family + f"-{year-delta}/techspec/")
    return sorted(candidates, key=lambda link: link in covered)


def columns(brand, url, soup):
    """A table is usable only with one model row and congruent ordered columns."""
    if not allowed(brand,url) or not url.endswith("/techspec/") or soup is None:
        return []
    canon = soup.select('link[rel="canonical"]')
    if len(canon) != 1 or canon[0].get("href") != url or not soup.title:
        return []
    title = soup.title.get_text(" ", strip=True)
    if "规格参数" not in title or "华硕" not in title:
        return []
    heading = re.split(r"[丨|]",title)[0].strip()
    rows = {}
    containers = set()
    for label in soup.select(".rowTableTitle"):
        key = _LABELS.get(label.get_text(" ",strip=True))
        if not key:
            continue
        row = label.parent.parent
        containers.add(id(row.parent))
        boxes = row.select(".rowTableItemViewBox")
        if len(boxes) != 1 or key in rows:
            return []
        groups = boxes[0].find_all("div",recursive=False)
        if len(groups) != 1:
            return []
        cells = groups[0].find_all("div",recursive=False)
        if any(not any("__rowTableItems_" in cls for cls in c.get("class",())) for c in cells):
            return []
        rows[key] = ["\n".join(" ".join(node.stripped_strings) for node in
                                (cell.find_all("p",recursive=False) or [cell])).strip() for cell in cells]
    count = len(rows.get("model", ()))
    if (len(containers)!=1 or not 1 <= count <= 64 or any(len(v)!=count for v in rows.values())
            or not {"cpu","gpu","memory","storage","display"} <= rows.keys()):
        return []
    result, codes = [], set()
    for index in range(count):
        col = {k:v[index] for k,v in rows.items()}
        model = col["model"].strip()
        code = re.fullmatch(r"(.*?)[（(]([A-Z][A-Z0-9-]{3,23})[)）]",model)
        if code:
            col["family"], col["model"] = code[1].strip(), code[2]
        elif re.fullmatch("[A-Z][A-Z0-9-]{3,23}",model):
            col["family"] = heading
        else:
            return []
        if not col["family"] or col["model"] in codes:
            return []
        codes.add(col["model"])
        result.append(col)
    return result
