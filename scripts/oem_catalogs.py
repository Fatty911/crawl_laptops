"""Parse public notebook catalogues. Discovery hints are not specification evidence."""

from collections import defaultdict
from html import unescape
import json
import re
from urllib.parse import urljoin

from scripts import oem_storefronts as shops


_THINK = ("ThinkPad", "ThinkBook")
_LENOVO_INDEX = "https://mactivity.lenovo.com.cn/smb/2024/11.html"
SEEDS = {
    "荣耀": ["https://www.honor.com/cn/laptops/"],
    "宏碁": ["https://www.acer.com.cn/category.html?parentid=324"],
    "神舟": ["https://www.hasee.com/goods/index/1","https://www.hasee.net/"],
    **shops.SEEDS,
    **{brand: [_LENOVO_INDEX, "https://psref.lenovo.com/"] for brand in _THINK},
}

_HONOR = re.compile(r"https://www\.honor\.com/cn/laptops/honor-[a-z0-9]+(?:-[a-z0-9]+)*/(?:spec/)?")
_STORE = re.compile(r"https://www\.honor\.com/cn/shop/product/([1-9][0-9]{5,18})\.html")
_ACER = re.compile(r"https://www\.acer\.com\.cn/(?:(?:predator_)?(?:category|product_list)\.html"
                   r"\?parentid=[1-9][0-9]{0,7}|house_view\.html\?productid=[0-9a-f]{6})")
_HASEE = re.compile(r"https://www\.hasee\.(?:com|net)/goods/(?:index/[1-9][0-9]{0,3}(?:/[1-9][0-9]{0,5})?|detail/[1-9][0-9]{0,9})/?")
_LENOVO_ITEM = re.compile(r"https://mitem\.lenovo\.com\.cn/product/([1-9][0-9]{5,15})\.html")
_NOTEBOOK = re.compile(r"笔记本|游戏本|电竞本|轻薄本|办公本")
_FIELDS = ("cpu", "gpu", "display", "memory", "storage", "weight", "battery", "ports")


def allowed(brand, url):
    """Only the exact public HTTPS roots and product routes of this brand."""
    if not isinstance(brand, str) or not isinstance(url, str) or len(url) > 500 or brand not in SEEDS:
        return False
    if url in SEEDS[brand]:
        return True
    return bool(shops.allowed(brand, url) or (brand == "荣耀" and (_HONOR.fullmatch(url) or _STORE.fullmatch(url)))
                or (brand == "宏碁" and _ACER.fullmatch(url))
                or (brand == "神舟" and _HASEE.fullmatch(url))
                or (brand in _THINK and _LENOVO_ITEM.fullmatch(url)))


def _link(brand, base, href):
    if (not isinstance(href, str) or not href or len(href) > 500 or href.startswith("//")
            or re.search(r"[\s\x00-\x1f\\%#]", href)):
        return None
    # Acer's header uses a single ../ from the origin's document root.
    if brand == "宏碁":
        href = href.removeprefix("../").removeprefix("./")
    if any(part in {".", ".."} for part in href.split("/")):
        return None
    url = href if ":" in href else urljoin(base, href)
    return url if allowed(brand, url) else None


def _bound(brand, url, soup):
    if soup is None or not allowed(brand, url):
        return False
    canonical = soup.select('link[rel~="canonical"]')
    if brand in shops.SEEDS:
        return len(canonical)==1 and canonical[0].get("href") in (
            (url, shops.MR) if brand == "机械革命" else (url,))
    if brand == "荣耀" and (_STORE.fullmatch(url) or url.endswith("/spec/")) and not canonical:
        return False
    if brand in _THINK and url == _LENOVO_INDEX:
        # The mobile campaign index declares both its desktop counterpart
        # and the corporate homepage. Neither is a product-specific URL.
        desktop = url.replace("://mactivity.", "://activity.")
        refs = {t.get("href") for t in canonical}
        if desktop in refs and refs <= {desktop, "https://b.lenovo.com.cn"}:
            return True
    return all(_link(brand, url, tag.get("href")) == url for tag in canonical)


def _text(tag):
    return " ".join(tag.get_text(" ", strip=True).split()) if tag else ""


def _honor_cards(soup):
    """Bind a store product group to the *same* official directory card."""
    for card in soup.select(".product-series-text_area"):
        titles = card.select("a[href] > h2.product-item_title")
        if len(titles) != 1:
            continue
        name = _text(titles[0])
        overview = _link("荣耀", SEEDS["荣耀"][0], titles[0].parent["href"])
        if (not name.startswith("荣耀") or len(name) > 86 or not overview
                or not _HONOR.fullmatch(overview) or overview.endswith("spec/")):
            continue
        # cid is a marketing parameter, not a SKU. Only drop this exact
        # numeric query from a product URL, never from arbitrary links.
        group = {t["data-ec-product-id"] for t in card.select("[data-ec-product-id]")}
        if len(group) != 1:
            continue
        for link in card.select("a[data-ec-product-id][href]"):
            shop = re.sub(r"\?cid=[0-9]+\Z", "", link["href"])
            match = _STORE.fullmatch(shop)
            if match and match[1] in group:
                yield overview + "spec/", shop, name
                break


def _honor_links(url, soup):
    if url == SEEDS["荣耀"][0]:
        for spec, shop, label in _honor_cards(soup):
            yield spec, label
            yield shop, label
            yield spec.removesuffix("spec/"), label
    for link in soup.select("a[href]"):
        candidate = _link("荣耀", url, link["href"])
        if not candidate or not _HONOR.fullmatch(candidate):
            continue
        label = _text(link.select_one(".product_name_text")) or _text(link)
        if not label.startswith("荣耀") or len(label) > 86:
            continue
        # Product paths use the same slug on the dedicated specification tab.
        overview = candidate.removesuffix("spec/")
        yield overview + "spec/", label
        yield overview, label


def _acer_links(url, soup):
    for link in soup.select("ul.nav-fir li > a[href]"):
        candidate = _link("宏碁", url, link["href"])
        name = _text(link)
        if not candidate or not name or "平板" in name:
            continue
        category = link.find_parent("ul", class_="nav-sec")
        parent = category.parent.find("a", recursive=False) if category else link
        if _NOTEBOOK.search(_text(parent)):
            yield candidate, name
    if not _NOTEBOOK.search(_text(soup.title)):
        return
    for item in soup.select(".container-cate .product-list .product-item"):
        name = _text(item.select_one("h3.product-title"))
        targets = {_link("宏碁", url, tag["href"]) for tag in item.select("a[href]")}
        targets.discard(None)
        if len(targets) == 1 and name and len(name) < 100:
            yield next(iter(targets)), name


def _lenovo_cards(brand, url, soup):
    """An official multi-product index can supply model hints, not the retail MTM."""
    for card in soup.select("a[href]"):
        target = _link(brand, url, card["href"])
        match = _LENOVO_ITEM.fullmatch(target or "")
        if not match:
            continue
        names = card.select(".content > p.title > .product-name")
        configs = card.select(".content > p.config")
        if len(names) != 1 or len(configs) != 1:
            continue
        name = _text(names[0])
        if not name.startswith(brand + " ") or len(name) > 120:
            continue
        if ({t["gcode"] for t in card.select("[gcode]")} == {match[1]}
                and {t["gimage"] for t in card.select("[gimage]")} == {match[1]}):
            yield target, name, _text(configs[0])


def _lenovo_columns(brand, url, soup):
    groups = defaultdict(set)
    for target, name, details in _lenovo_cards(brand, url, soup):
        groups[target].add((name, details))
    for target, candidates in groups.items():
        if len(candidates) != 1:
            continue
        name, details = next(iter(candidates))
        # Only use the explicit CPU / OS / RAM / SSD / GPU / display layout.
        parts = [part.strip() for part in details.split("/")]
        if len(parts) not in (6, 7):
            continue
        cpu, system, memory, storage, gpu, display = parts[:6]
        if (not re.search(r"\d{3,5}[A-Za-z]", cpu) or "Windows" not in system
                or not re.match(r"\d+\s*G", memory, re.I) or not re.match(r"\d+\s*[GT]B", storage, re.I)
                or not re.search(r"RTX|GTX|显卡|显存|核显|集显|Radeon|Arc", gpu, re.I)
                or not re.match(r"\d+(?:\.\d+)?\s*英寸", display)):
            continue
        family = re.match(r"^Think(?:Book|Pad)\s+\S+\s+(?:AI\s*)?20[0-9]{2}(?![0-9])", name)
        yield dict(model=name, family=family[0] if family else name, family_only=True,
                   cpu=cpu, gpu=gpu, display=display, memory=memory, storage=storage,
                   weight="", battery="", ports="", sku_id=_LENOVO_ITEM.fullmatch(target)[1])


def _hasee_links(url, soup):
    for a in soup.select("a[href]"):
        dest = _link("神舟",url,a["href"])
        name = _text(a)
        if (dest and len(name) <= 100 and (_NOTEBOOK.search(name) or "战神" in name)
                and "台式" not in name):
            yield dest,name


def discover(brand, url, soup):
    """Return deduplicated same-brand catalogue links. Never execute page scripts."""
    if not _bound(brand, url, soup):
        return []
    if brand in shops.SEEDS:
        return shops.discover(brand, url, soup)
    parser = {"荣耀": _honor_links, "宏碁": _acer_links, "神舟": _hasee_links}.get(brand)
    names = defaultdict(set)
    if brand in _THINK:
        links = ((target, name) for target, name, _ in _lenovo_cards(brand, url, soup))
    elif parser:
        links = parser(url, soup)
    else:
        return []
    for candidate, label in links:
        if candidate != url and allowed(brand, candidate):
            names[candidate].add(label)
    return [(target, next(iter(labels))) for target, labels in names.items() if len(labels) == 1]


def _honor_columns(soup):
    titles = soup.select("h1.product-name")
    panels = soup.select(".product-specs-v2 .products-spec-component-list")
    if len(titles) != 1 or len(panels) != 1:
        return []
    family = _text(titles[0])
    if (not family.startswith("荣耀") or len(family) > 86
            or any(t["data-productname"].strip() != family for t in titles[0].select("[data-productname]"))):
        return []
    panel = panels[0]
    specs = {}
    for cell in panel.select(".products-spec-component-list-item-right-item-list-item"):
        labels = cell.find_all("h3", recursive=False)
        if len(labels) != 1:
            continue
        # p4 includes test conditions, e.g. the display brightness *during*
        # a battery test. The p2 in the same field is the specification.
        values = cell.select('.products-spec-component-list-item-desc-container > '
                             '.cc-product-content-container[data-class="p2"][data-value]')
        key = _text(labels[0])
        if len(values) != 1 or key in specs:
            return []
        value = values[0]["data-value"].strip()
        if value and len(value) <= 1024 and not re.search(r"[<>\ufffd]", value):
            specs[key] = value
    screen = ("屏幕尺寸", "屏幕分辨率", "屏幕类型", "屏幕色域", "亮度", "刷新率")
    row = dict(model=family, family=family, family_only=True, cpu=specs.get("处理器型号", ""),
               gpu=specs.get("显卡类型", ""), memory=specs.get("内存容量", ""),
               storage=specs.get("硬盘类型", ""), battery=specs.get("电池", ""),
               ports=specs.get("接口", ""), weight="",
               display="\n".join(f"{label}：{specs[label]}" for label in screen if label in specs))
    if not any(row[k] for k in _FIELDS):
        return []
    # A family can offer several CPUs and GPUs. Preserve these lists in a
    # single column. Only measured weights explicitly tied to a finish split.
    weight = specs.get("机身重量", "")
    if re.fullmatch(r"约?\s*\d+(?:\.\d+)?\s*(?:kg|g|千克|克)", weight, re.I):
        return [dict(row, weight=weight)]
    colours = {tag["alt"].strip() for tag in panel.select("img.exterior[alt]") if tag["alt"].strip()}
    weights = {}
    for line in weight.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([^：:]{1,20})[：:]\s*约?\s*\d+(?:\.\d+)?\s*(?:kg|g|千克|克)", line.strip(), re.I)
        if not match:
            return [row]
        for colour in match[1].split("/"):
            name = colour.strip()
            if name not in colours or name in weights:
                return [row]
            weights[name] = line.strip()
    return [dict(row, variant=name, weight=label) for name, label in weights.items()] or [row]


def _structured_product(brand, url, soup):
    """One canonical Product only, never a carousel, aggregate or price range."""
    if len(soup.select('link[rel~="canonical"]')) != 1:
        return []
    products = []
    for node in soup.select('script[type="application/ld+json"]'):
        try:
            obj = json.loads(node.string or "")
        except (ValueError,RecursionError):
            continue
        if isinstance(obj,dict) and obj.get("@type")=="Product":
            products.append(obj)
    if len(products)!=1:
        return []
    product=products[0]
    owner=product.get("brand")
    if isinstance(owner,dict):
        owner=owner.get("name")
    name,sku=product.get("name"),product.get("sku")
    if (product.get("url")!=url or not isinstance(name,str) or len(name)>140
            or not isinstance(owner,str) or owner not in (brand, "联想" if brand in _THINK else brand)
            or not name.startswith(brand) or not isinstance(sku,str) or not re.fullmatch("[a-zA-Z0-9_-]{3,40}",sku)
            or product.get("hasVariant") or product.get("isVariantOf") or "台式" in name):
        return []
    mapping={"处理器":"cpu","显卡":"gpu","屏幕":"display","内存":"memory","硬盘":"storage",
             "机身重量":"weight","笔记本重量":"weight","电池容量":"battery","接口":"ports"}
    rows={}
    props=product.get("additionalProperty",[])
    if not isinstance(props,list):
        return []
    for prop in props:
        if not isinstance(prop,dict) or prop.get("@type")!="PropertyValue" or not isinstance(prop.get("name"),str):
            continue
        k=mapping.get(prop["name"])
        v=prop.get("value")
        if k:
            if k in rows or not isinstance(v,str) or not 1<=len(v)<=500:
                return []
            rows[k]=v
    if not {"cpu","gpu","memory","storage","display"}<=rows.keys():
        return []
    return [dict(model=sku,family=name,**rows)]


def columns(brand, url, soup):
    """Do not manufacture product columns from shop cards, navigation or script shells."""
    if not _bound(brand, url, soup):
        return []
    if brand in shops.SEEDS:
        return shops.columns(brand, url, soup)
    if brand == "荣耀" and url.endswith("/spec/"):
        return _honor_columns(soup)
    if brand in _THINK and url == _LENOVO_INDEX:
        return list(_lenovo_columns(brand, url, soup))
    if ((brand=="神舟" and "/goods/detail/" in url)
            or brand in _THINK and _LENOVO_ITEM.fullmatch(url)
            or brand=="宏碁" and "house_view.html?" in url):
        return _structured_product(brand,url,soup)
    return []


# The store page's H1 describes the default selection. Match each explicit
# SKU against its own structured option records instead. No JS is executed.
_ID = r'([1-9][0-9]{5,18})'
_SKU = re.compile(r'ec\.product\.setSku\("' + _ID + r'"\s*,\s*\{[^{}]{0,1200}?'
                  r',\s*name\s*:\s*"([^"\\]{1,1600})"\s*,')
_ATTR = re.compile(r'ec\.product\.addSkuAttr\("' + _ID + r'"\s*,\s*"[0-9]+"\s*,\s*'
                   r'"([^"\\]{1,90})"\s*,\s*"[0-9]+"\s*,\s*"([^"\\]{1,300})"\s*,')
_CONFIG = re.compile(
    r"(?P<year>20\d{2})\s+(?P<size>\d{2}(?:\.\d+)?)\s*(?:英寸|吋)\s+"
    r"(?P<cpu>(?P<tier>U[3579])\s+(?P<chip>\d{3,5}H[XKS]?(?: Plus)?))\s+"
    r"Windows \d+ [^\s]{1,20}\s+(?P<gpu>RTX\s*\d{4}(?:\s*Ti)?)\s+"
    r"(?P<memory>\d{1,3}GB)\s+(?P<storage>\d{1,4}[GT]B)\s+(?P<variant>[\u4e00-\u9fff]{1,16})"
)


def _store_skus(soup, group, family):
    blocks = [t.string for t in soup.select("script:not([src])")
              if t.string and "ec.product.setSku(" in t.string]
    if len(blocks) != 1 or len(blocks[0]) > 2_000_000:
        return
    block = blocks[0]
    if (re.findall(r'ec\.product\.id\s*=\s*"(\d+)"\s*;', block) != [group]
            or [unescape(x) for x in re.findall(r'ec\.product\.name\s*=\s*"([^"\\]+)"\s*;', block)]
            != [family]):
        return
    names = defaultdict(set)
    attrs = defaultdict(lambda: defaultdict(set))
    for sku, name in _SKU.findall(block):
        names[sku].add(unescape(name))
    for sku, label, value in _ATTR.findall(block):
        attrs[sku][unescape(label)].add(unescape(value))
    for sku, choices in names.items():
        if len(choices) != 1:
            continue
        title = next(iter(choices))
        if not title.startswith(family + " "):
            continue
        values = _CONFIG.fullmatch(title[len(family) + 1:])
        if not values:
            continue
        attr = attrs[sku]
        combo = "|".join(values[k] for k in ("tier", "gpu", "memory", "storage"))
        if (attr["颜色"] == {values["variant"]} and attr["套餐"] == {"官方标配"}
                and {s.replace(" ", "") for s in attr["配置"]} == {combo.replace(" ", "")}):
            yield sku, title, values


def _supported(row, values):
    """Options only corroborate a combination explicitly sold on that page."""
    chip = values["chip"].replace(" ", "")
    cpus = re.findall(r"Ultra\s*([3579])\s*(?:Processor|处理器)\s*(\d{3,5}H[XSK]?(?:\s*Plus)?)\b",
                      row["cpu"])
    gpus = re.findall(r"\bRTX\s*(\d{4}(?:\s*Ti)?)\b", row["gpu"], re.I)
    memory = re.findall(r"(?<![\d*])(\d+)(?:\(\d+\*\d+\))?GB\b", row["memory"])
    return (any(tier == values["tier"][-1] and model.replace(" ", "") == chip for tier, model in cpus)
            and values["gpu"].replace(" ", "") in {"RTX" + g.replace(" ", "") for g in gpus}
            and values["memory"] in {m + "GB" for m in memory}
            and values["storage"] in re.findall(r"\b\d+[TG]B\b", row["storage"])
            and re.search(r"屏幕尺寸：\s*" + re.escape(values["size"]) + r"\s*(?:英寸|吋)", row["display"]) is not None)


def finish_weight(col):
    """Recheck the joined store identity and the literal finish-to-weight mapping."""
    if (not _STORE.fullmatch(col.get("shop_url") or "") or not _HONOR.fullmatch(col.get("url") or "")
            or not col["url"].endswith("/spec/") or col.get("directory_url") != SEEDS["荣耀"][0]
            or not re.fullmatch(_ID, col.get("sku_id") or "")):
        return False
    family = col.get("family") or ""
    name, _, year = family.rpartition(" ")
    title = col.get("model") or ""
    if not name or not title.startswith(family + " "):
        return False
    values = _CONFIG.fullmatch(title[len(name)+1:])
    if (not values or values["year"] != year or any(values[k] != col.get(k) for k in
            ("cpu", "gpu", "memory", "storage", "variant"))):
        return False
    finish = values["variant"]
    return (bool(re.fullmatch(re.escape(finish) + r"[：:]\s*约?\s*\d+(?:\.\d+)?\s*(?:kg|g|千克|克)",
                              col.get("weight") or "", re.I))
            and re.search(r"屏幕尺寸：\s*" + re.escape(values["size"]) + r"\s*(?:英寸|吋)", col["display"]) is not None)


def combine(brand, documents):
    """Join official pages through a unique catalogue card and explicit finish."""
    if brand != "荣耀":
        return []
    index = SEEDS[brand][0]
    if not _bound(brand, index, documents.get(index)):
        return []
    cards = set(_honor_cards(documents[index]))
    result = []
    for spec, shop, family in sorted(cards):
        if (sum(a == spec or b == shop for a, b, _ in cards) != 1
                or not _bound(brand, shop, documents.get(shop))):
            continue
        rows = columns(brand, spec, documents.get(spec))
        by_finish = {row["variant"]: row for row in rows if row.get("variant") and row["family"] == family}
        if not by_finish:
            continue
        group = _STORE.fullmatch(shop)[1]
        for sku, title, values in _store_skus(documents[shop], group, family):
            row = by_finish.get(values["variant"])
            if not row or not _supported(row, values):
                continue
            # Retain the display options and the original colour-qualified
            # weight. A store configuration does not choose a panel version.
            bound = dict(row, model=title, sku_id=sku, family=family + " " + values["year"],
                         cpu=values["cpu"], gpu=values["gpu"], memory=values["memory"],
                         storage=values["storage"])
            result.append((spec, shop, bound))
    return result
