"""Discover unranked PConline variants only via a ranked product's own series."""
from __future__ import annotations

from collections import Counter
import hashlib
import re
import time
import unicodedata

from bs4 import BeautifulSoup
import requests

from scripts import crawl_pconline as pc, pc_focus, pc_series
from scripts.aws_batch import MIN_ROWS, MAX_ROWS
from scripts.crawler_utils import detail_delisted, utc_now

SERIES_LIMIT = 3
DETAIL_LIMIT = 8


def _page(session, url, deadline):
    remaining = deadline - time.monotonic()
    if remaining < 35:
        return None
    # Use the existing paced, loopback-only transport. Never follow a series
    # redirect to a different product or silently retry a rejection.
    response = session.get(url, timeout=15, allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200 or response.url != url:
        return None
    try:
        html = response.content.decode("utf-8")
    except UnicodeDecodeError:
        html = response.content.decode("gb18030", "replace")
    soup = BeautifulSoup(html, "html.parser")
    soup._raw_response_content = response.content
    if detail_delisted(soup):
        return None
    return soup, hashlib.sha256(response.content).hexdigest()


def _name(value):
    return "".join(unicodedata.normalize("NFKC", value or "").split())


def _detail(session, card, deadline):
    url = card["source_url"]
    detail = url[:-5] + "_detail.html"
    page = _page(session, detail, deadline)
    if not page:
        return None
    soup, digest = page
    title = soup.title.get_text(strip=True) if soup.title else ""
    if "参数_" not in title or pc_series.series_url(soup) != card["series_proof"]["url"]:
        return None
    row = dict(card, spec_url=detail, detail_title=title.split("参数_", 1)[0],
               detail_sha256=digest, fetched_at=utc_now(), series_url=pc_series.series_url(soup))
    if not pc_series.valid_proof(row):
        return None
    specs = pc.parse_specs(soup)
    if not specs:
        return None
    row.update(pc.title_fields(card["title"]))
    quote = pc.listing_price(soup, detail, url)
    if quote:
        row.update(price=quote, price_url=detail, price_checked_at=row["fetched_at"])
    return pc.apply_detail_specs(row, specs)


def collect(session, ranked, published, focus, deadline, *, slot=0):
    """Replace only spare non-targeted filler. Keep >=50 real ranking observations."""
    if len(ranked) < MIN_ROWS or not focus:
        return ranked
    capacity = min(DETAIL_LIMIT, MAX_ROWS - max(MIN_ROWS, sum(r.get("gap_target") is True for r in ranked)))
    if capacity <= 0:
        return ranked
    known = {row.get("source_urls", {}).get("PConline") for row in published}
    seen = {row["source_product_id"] for row in ranked}
    seeds = {}
    for row in ranked:
        series = row.get("series_url")
        if (not series or row.get("gap_target") is not True or row.get("crawl_warning")
                or not re.fullmatch(r"[1-9][0-9]{0,19}", row["source_product_id"])
                or not row["source_url"].endswith("/" + row["source_product_id"] + ".html")
                or row.get("cache_fallback") or row.get("spec_url") != row["source_url"][:-5] + "_detail.html"
                or not re.fullmatch(r"https://product\.pconline\.com\.cn/notebook/series/[1-9][0-9]{0,19}\.html", series)):
            continue
        if focus.get(pc_focus.family_hint(row)):
            seeds.setdefault(series, row)
    candidates = []
    stats = Counter()

    def finish():
        # Children carry no rank and are never counted toward the source minimum.
        print("PConline series", dict(stats), flush=True)
        if not stats["verified"]:
            return ranked
        room = MAX_ROWS - stats["verified"]
        ordered = sorted(ranked, key=lambda r: (r.get("gap_target") is not True, r["source_rank"]))
        return ordered[:room]

    # Avoid spending every day's series budget on the same top-ranked models.
    options = list(seeds.items())
    start = slot * SERIES_LIMIT % len(options) if options else 0
    for url, seed in (options[start:] + options[:start])[:SERIES_LIMIT]:
        try:
            page = _page(session, url, deadline)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (401, 403, 429):
                return finish()
            continue
        except requests.RequestException:
            continue
        if not page:
            continue
        stats["pages"] += 1
        cards = pc_series.series_cards(page[0], url, page[1])
        if not any(c["source_url"] == seed["source_url"] and _name(c["title"]) == _name(seed["title"])
                   for c in cards):
            continue
        for card in cards:
            if (card["source_product_id"] in seen or card["source_url"] in known
                    or card["source_url"].rsplit("/", 1)[0] != seed["source_url"].rsplit("/", 1)[0]):
                continue
            priority = pc_focus.hint_priority(card, focus)
            if priority is not None:
                candidates.append((priority, seed, card))
    counts = Counter(c["source_product_id"] for _, _, c in candidates)
    for _, seed, card in sorted(candidates, key=lambda c: (c[0], c[1]["source_rank"], c[2]["source_product_id"])):
        if stats["attempted"] >= capacity or deadline - time.monotonic() < 35:
            break
        if counts[card["source_product_id"]] != 1:
            continue
        stats["attempted"] += 1
        try:
            detail = _detail(session, card, deadline)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (401, 403, 429):
                break
            continue
        except requests.RequestException:
            continue
        if detail:
            seed.setdefault("pc_siblings", []).append(detail)
            stats["verified"] += 1
    return finish()
