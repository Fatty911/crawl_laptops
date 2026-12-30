"""Small allowlisted XML discovery surface. No sitemap response is a product observation."""
import re
import time
from urllib.parse import urlsplit
from xml.parsers import expat

import requests

from scripts.oem_evidence import SEEDS, allowed
from scripts.oem_storefronts import HP, MR

ROOTS = {
    "机械革命": "https://www.mechrevo.com/sitemap.xml",
    "荣耀": "https://www.honor.com/cn/sitemap.xml",
    "惠普": HP+"sitemap.xml",
}
# The HP store index contains several partitions, including a 10 MB URL set.
MAX_MAPS = 5
MAX_BYTES = 12 << 20
MAX_LOCATIONS = 50000
_CHILD = re.compile(re.escape(HP) + r"sitemap-1-[1-9][0-9]?\.xml")
_NS = "http://www.sitemaps.org/schemas/sitemap/0.9}"


def product(brand, url):
    """Canonical public product routes only. Never derive or increment a shop ID."""
    if not isinstance(url, str) or len(url)>340 or not re.fullmatch(r"https://[a-z0-9.-]+/[a-z0-9./-]+",url):
        return ""
    if url in SEEDS.get(brand, ()) or re.search(r"desktop|iminipro|mini-pc|monitor|printer|accessories",url):
        return ""
    if brand == "荣耀":
        if not url.startswith("https://www.honor.com/cn/laptops/honor-") or not url.endswith("/"):
            return ""
        if not url.endswith("/spec/"):
            url += "spec/"
    if brand == "机械革命":
        url = url.removesuffix("/")
        if not url.startswith(MR+"products/"):
            return ""
    if brand == "华硕" and url.endswith("/") and not url.endswith("/techspec/"):
        url += "techspec/"
    if brand == "惠普" and not re.search(r"-(?:laptop|notebook|omen|victus|book)-|/hyperx-",url):
        return ""
    if brand not in (*ROOTS, "华硕") or not allowed(brand,url):
        return ""
    return url


def locations(chunks, brand, index=False):
    """Parse a complete map incrementally, retaining only direct locs of the expected type."""
    parser = expat.ParserCreate(namespace_separator="}")
    stack, found = [], {}
    text = []
    count = 0
    path = ["sitemapindex", "sitemap", "loc"] if index else ["urlset", "url", "loc"]

    def reject(*_):
        raise ValueError("unsupported sitemap XML")

    def start(name, attrs):
        stack.append(name.removeprefix(_NS))
        if len(stack)>16 or stack[0] != path[0] or len(stack)>3 and stack[:3]==path:
            reject()
        if stack==path:
            text.clear()

    def characters(value):
        if stack==path:
            if len(value)>500 or len(text)>16:
                reject()
            text.append(value)

    def end(name):
        nonlocal count
        if stack==path:
            count += 1
            if count>MAX_LOCATIONS:
                reject()
            dest = "".join(text).strip()
            if index:
                if brand == "惠普" and _CHILD.fullmatch(dest):
                    found[dest] = None
            elif len(found)<1500:
                link = product(brand,dest)
                if link:
                    found[link] = None
        stack.pop()

    parser.StartDoctypeDeclHandler = parser.ExternalEntityRefHandler = parser.EntityDeclHandler = reject
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = characters
    size = 0
    for chunk in chunks:
        size += len(chunk)
        if size > MAX_BYTES:
            reject()
        parser.Parse(chunk, False)
    parser.Parse(b"", True)
    return list(found)


def discover(brands, session, deadline, check_live, refused, slot):
    """Only fixed regional maps and one level of explicitly listed HP partitions."""
    pending = [(b,u,b=="惠普") for b,u in ROOTS.items() if b in brands]
    hints = {}
    attempts = successes = 0
    while pending and attempts<MAX_MAPS and deadline-time.monotonic()>90:
        brand,url,index = pending.pop(0)
        host = urlsplit(url).netloc
        if host in refused:
            continue
        check_live()
        attempts += 1
        try:
            with session.get(url,stream=True,timeout=18,allow_redirects=False,
                             headers={"Referer":"https://"+host+"/"}) as response:
                if response.status_code in (401,403,429):
                    refused.add(host)
                if (response.status_code!=200 or response.url!=url
                        or response.headers.get("Content-Type","").split(";")[0].lower().strip()
                        not in {"application/xml","text/xml"}):
                    continue

                def chunks():
                    for chunk in response.iter_content(65536):
                        if time.monotonic()>=deadline:
                            raise ValueError("map deadline")
                        yield chunk

                links = locations(chunks(),brand,index)
        except (requests.RequestException, expat.ExpatError, ValueError, LookupError):
            continue
        successes += 1
        if index and links:
            pos = slot % len(links)
            pending.extend((brand,v,False) for v in (links[pos:]+links[:pos])[:2])
        else:
            hints.update((link,brand) for link in links)
    return hints, dict(map_requests=attempts, maps_read=successes, map_links=len(hints))
