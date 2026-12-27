"""Parse PConline series links without treating them as ranked observations."""

import hashlib
import re
import unicodedata

if __package__:
    from .crawler_utils import infer_brand
else:
    from crawler_utils import infer_brand


_ORIGIN = "https://product.pconline.com.cn"
_ROOT = re.escape(_ORIGIN) + r"/notebook/"
_SERIES = re.compile(_ROOT + r"series/[1-9][0-9]{0,19}\.html")
_PRODUCT = re.compile(_ROOT + r"([a-z0-9][a-z0-9_-]*)/([1-9][0-9]{0,19})\.html")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_NAVIGATION = re.compile(
    r"^(?:查看|更多|全部|对比|加入对比|导航|参数|配置|详情|报价|购买|去购买|上一|下一|首页|末页|"
    r"返回|点击|共\d+款|第\d+页|https?://)|(?:系列产品|系列报价|详细参数|参数配置|商品详情)$"
)


def _href(link):
    # Expand only root- and protocol-relative forms. Do not normalize dot
    # segments, unescape path components, or drop query strings or fragments.
    href = link.get("href")
    if not isinstance(href, str):
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/notebook/"):
        return _ORIGIN + href
    return href


def _product(url):
    match = _PRODUCT.fullmatch(url) if isinstance(url, str) else None
    return match if match and match[1] != "series" else None


def _title(text):
    if not isinstance(text, str):
        return ""
    value = " ".join(unicodedata.normalize("NFKC", text).split())
    compact = value.replace(" ", "")
    if (not compact or _NAVIGATION.search(compact) or not re.search(r"[A-Za-z\u4e00-\u9fff]", compact)
            or re.search(r"[<>\ufffd\x00-\x1f\u200b-\u200f\ufeff]", compact)):
        return ""
    return value


def _key(text):
    return _title(text).replace(" ", "")


def _content_link(link):
    return not (link.find_parent("nav") or link.find_parent(attrs={"role": "navigation"}))


def series_url(soup):
    """Only the native all-models control links a detail to its series."""
    if soup is None:
        return None
    urls = {_href(a) for a in soup.select("a.fc-gray[href]")
            if _content_link(a) and "查看全部型号" in "".join(a.get_text().split())}
    valid = {url for url in urls if _SERIES.fullmatch(url)}
    return next(iter(valid)) if len(valid) == 1 else None


def series_cards(soup, url, sha256):
    """Return discovery cards only. Never borrow the seed SKU's price or rank."""
    if (soup is None or not isinstance(url, str) or not _SERIES.fullmatch(url)
            or not isinstance(sha256, str) or not _DIGEST.fullmatch(sha256)):
        return []
    # get_html retains response bytes. Hash those, not reserialized DOM text.
    raw = getattr(soup, "_raw_response_content", None)
    if raw is not None and (not isinstance(raw, (bytes, bytearray)) or hashlib.sha256(raw).hexdigest() != sha256):
        return []
    cards, ambiguous, primary_dirs = {}, set(), set()
    for link in soup.select("a.series-core-diff__prod-name[href], a.product-meta__title[href]"):
        product = _href(link)
        match = _product(product)
        title = _title(link.get_text(" ", strip=True))
        if not match or not title or not _content_link(link):
            continue
        directory, key = match.groups()
        if "product-meta__title" in link.get("class", []):
            primary_dirs.add(directory)
        if key in cards:
            _, previous, name = cards[key]
            if product != previous or _key(name) != _key(title):
                ambiguous.add(key)
        else:
            cards[key] = (directory, product, title)

    # Without a primary product, a mixed-brand list is not a unique directory.
    allowed = primary_dirs or {folder for folder, _, _ in cards.values()}
    if len(allowed) != 1:
        return []
    return [
        dict(source="PConline", atomic_source_names=["PConline"], source_category="PConline notebook",
             source_product_id=key, source_url=product, title=title, model=title,
             brand=infer_brand(title), currency="CNY", gap_target=True,
             series_proof={"url": url, "title": title, "sha256": sha256})
        for key, (directory, product, title) in cards.items()
        if directory in allowed and key not in ambiguous
    ]


def valid_proof(row):
    """Check a fresh, unranked observation before the separate hardware match."""
    if (not isinstance(row, dict) or row.get("source") != "PConline"
            or row.get("atomic_source_names") != ["PConline"] or row.get("gap_target") is not True
            or any(k in row for k in ("source_rank", "source_ranks", "source_urls"))
            or row.get("cache_fallback") or row.get("crawl_warning")
            or row.get("from_cache") or row.get("cached") or row.get("error")):
        return False
    proof = row.get("series_proof")
    if (not isinstance(proof, dict) or set(proof) != {"url", "title", "sha256"}
            or row.get("series_url", proof["url"]) != proof["url"]
            or not isinstance(proof["url"], str) or not _SERIES.fullmatch(proof["url"])):
        return False
    for digest in (proof["sha256"], row.get("detail_sha256")):
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            return False
    url = row.get("source_url")
    match = _product(url)
    title = _key(row.get("title"))
    return bool(match and match[2] == row.get("source_product_id")
                and row.get("spec_url") == url[:-5] + "_detail.html"
                and title and title == _key(proof["title"]) == _key(row.get("detail_title"))
                and title == _key(row.get("model", row["title"])))
