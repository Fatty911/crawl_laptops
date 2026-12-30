"""Public HP Store configuration sheets and MECHREVO family specifications."""
from collections import defaultdict
import json
import re

HP = "https://www.hpstore.cn/"
MR = "https://www.mechrevo.com/cn/"
SEEDS = {
    "惠普": [HP+"laptops-tablets/personal-laptops/omen-laptops.html", HP+"laptops-tablets/laptop-gaming.html"],
    "机械革命": [MR, MR+"series/game"],
}
_HP_PRODUCT = re.compile(re.escape(HP) + r"(?:hp-|hyperx-|victus-)[a-z0-9-]{4,110}-([a-z0-9]{5}pa)(?:-\d)?\.html")
_MR_PRODUCT = re.compile(re.escape(MR) + r"products/[a-z0-9][a-z0-9-]{2,66}")
_HP_TITLE = re.compile(r"惠普\s*\(HP\)\s*(.{1,48}?\d{2}(?:\.\d+)?)\s*英寸(?:游戏)?笔记本电脑\s+"
                       r"([a-zA-Z]{2}\d{4}[a-zA-Z]{2})\s*-\s*[\u4e00-\u9fff]{1,6}")


def allowed(brand, url):
    if brand == "惠普":
        return bool(_HP_PRODUCT.fullmatch(url))
    # Preserve legacy packets; the JS-only mall is no longer a discovery root.
    return brand == "机械革命" and (url == "https://mall.mechrevo.com/game" or bool(_MR_PRODUCT.fullmatch(url)))


def text(node):
    return " ".join(node.get_text(" ", strip=True).split())


def _hp_links(soup):
    for a in soup.select("a.product-item-link[href]"):
        # The directory form redirects to the identical product basename.
        # Construct only a strict same-origin hint and require a canonical sheet.
        link = re.fullmatch(re.escape(HP) + r"(?:laptops-tablets/(?:[a-z0-9-]+/){0,3})?([a-z0-9-]+\.html)",
                            a["href"])
        name = _HP_TITLE.fullmatch(text(a))
        if link and name and _HP_PRODUCT.fullmatch(HP+link[1]):
            yield HP+link[1], "惠普"+name[1].strip()


def _hp_sheet(url, soup):
    product = _HP_PRODUCT.fullmatch(url)
    if not product or len(soup.select("h1")) != 1 or not soup.title:
        return []
    heading = text(soup.h1)
    name = _HP_TITLE.fullmatch(heading)
    if not name or "-"+name[2].lower()+"-" not in url:
        return []
    specs = {}
    for field in soup.select("dl.product-spec-attribute"):
        values = field.select(":scope > dd[data-th] > h4.value")
        if len(values) != 1:
            return []
        label = values[0].parent["data-th"].strip()
        if not label or label in specs:
            return []
        specs[label] = text(values[0])
    sku = product[1].upper()
    expected = specs.get("产品名称", "")
    if (specs.get("SKU") != sku or specs.get("产品类型") != "笔记本电脑"
            or not expected.startswith(heading+" - ") or not expected.endswith("("+sku+")")
            or not text(soup.title).startswith(expected+" - ")):
        return []
    fields = {"cpu":"处理器", "gpu":"显卡", "display":"显示屏", "storage":"硬盘说明"}
    row = {k:specs.get(label, "") for k,label in fields.items()}
    if any(not v or len(v)>450 or re.search(r"可选|选配|或|多种", v) for v in row.values()):
        return []
    # Do not mistake the maximum supported capacity or GPU VRAM for installed RAM.
    memory = re.match(r"(\d+)\s*GB\b", specs.get("内存（标配）", ""), re.I)
    layout = re.fullmatch(r"(\d+)\s*[x×]\s*(\d+)\s*GB", specs.get("内存布局", ""), re.I)
    if (not memory or not layout or int(memory[1]) != int(layout[1])*int(layout[2])
            or re.search(r"可选|选配|或|\d+\s*GB\s*/", specs["内存（标配）"], re.I)):
        return []
    row.update(model=sku, family="惠普"+name[1].strip(), memory=memory[1]+"GB",
               battery=specs.get("电池类型", ""), ports=specs.get("端口", ""))
    if not specs.get("重量说明（公制）"):
        row["weight"] = specs.get("重量", "")
    return [row]


def _nuxt(url, soup):
    # The vendor sets the homepage canonical on every product. Its server-rendered
    # state also records the precise route. Read only JSON references, never JS.
    nodes = soup.select('script#__NUXT_DATA__[type="application/json"]')
    if len(nodes) != 1 or not nodes[0].string:
        return []
    try:
        a = json.loads(nodes[0].string)
    except (ValueError, RecursionError):
        return []
    if (not isinstance(a, list) or not 2 < len(a) <= 50000 or a[0] != ["ShallowReactive", 1]
            or not isinstance(a[1], dict)):
        return []
    route = a[1].get("path")
    return a if (type(route) is int and 1 < route < len(a) and a[route] == "/"+url[len(MR):]) else []


def _mr_links(url, soup):
    data = _nuxt(url, soup)
    names = defaultdict(set)
    for entry in data:
        if not isinstance(entry, dict):
            continue
        pair = [entry.get(k) for k in ("direct_to","title")]
        if all(type(k) is int and 1 < k < len(data) and isinstance(data[k], str) for k in pair):
            names[data[pair[0]]].add(data[pair[1]])
    for a in soup.select('a[href^="/cn/products/"]'):
        link = MR + a["href"][4:]
        if not _MR_PRODUCT.fullmatch(link):
            continue
        titles = names[a["href"][3:]]
        slide = a.find_parent(class_="banner-slide")
        if not titles and slide:
            titles = {img["alt"].strip() for img in slide.select("img[alt]") if img["alt"].strip()}
        title = next(iter(titles)) if len(titles)==1 else ""
        yield link, "机械革命"+title if 0<len(title)<60 else ""


def _mr_sheet(url, soup):
    if not _MR_PRODUCT.fullmatch(url) or not _nuxt(url, soup) or not soup.title:
        return []
    products = soup.select(".product-detail-page")
    if len(products) != 1:
        return []
    section = products[0]
    headings = section.select("h3.product-name")
    if len(headings)!=1:
        return []
    family = text(headings[0])
    if (not family or len(family)>50 or text(soup.title)!=family+" - 机械革命"
            or not any(a["href"] == "/cn/"+url[len(MR):]+"/supports"
                       for a in section.select(".nav-links a[href]"))):
        return []
    batteries = [text(n) for n in section.select(".battery-part .extra-subtitle")]
    cpus = [text(n) for n in section.select(".cpu-top-left .title3")]
    gpus = [text(n) for n in section.select(".choice-tags .choice-tag")]
    if len(batteries)!=1 or len(cpus)!=1 or not gpus:
        return []
    # Never cross-product optional processors/graphics or use charger watts.
    cell = re.fullmatch(r"(?:超强\d+W\s*\w*适配器\s*)?(\d+(?:\.\d+)?Wh(?:高密度)?大电池)", batteries[0], re.I)
    if not cell or not all(re.fullmatch(r"RTX\s*\d{4}(?:\s*Ti)?", g, re.I) for g in gpus):
        return []
    return [dict(family="机械革命"+family, model=family, family_only=True, cpu=cpus[0],
                 gpu="\n".join(gpus), battery=cell[1])]


def discover(brand, url, soup):
    if url not in SEEDS[brand]:
        return []
    labels = defaultdict(set)
    for link, name in (_hp_links(soup) if brand == "惠普" else _mr_links(url, soup)):
        if name:
            labels[link].add(name)
        else:
            labels.setdefault(link,set())
    return [(u, next(iter(v)) if len(v)==1 else "") for u,v in labels.items()]


def columns(brand, url, soup):
    if brand == "惠普":
        return _hp_sheet(url, soup)
    return _mr_sheet(url, soup)
