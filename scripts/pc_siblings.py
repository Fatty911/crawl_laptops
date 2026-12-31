"""Discover unranked PConline variants through verified series and independent catalogue cards."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import re
import time
import unicodedata

from bs4 import BeautifulSoup
import requests

from scripts import crawl_pconline as pc, pc_focus, pc_series
from scripts.aws_batch import (MIN_ROWS, MAX_ROWS, PC_CATALOG_PAGES, PC_CATALOG_SERIES, PC_CATALOG_DETAILS, series_members,
                               PC_SERIES_LIMIT as SERIES_LIMIT, PC_SIBLING_LIMIT as DETAIL_LIMIT)
from scripts.crawler_utils import detail_delisted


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
    if "参数_" not in title:
        return None
    row = dict(card, spec_url=detail, detail_title=title.split("参数_", 1)[0],
               detail_sha256=digest, fetched_at=datetime.now(timezone.utc).isoformat())
    if "catalog_proof" in card:
        if "series_proof" in card:
            row["series_url"] = pc_series.series_url(soup)
        if not pc_series.valid_catalog(row):
            return None
    else:
        row["series_url"] = pc_series.series_url(soup)
        if not row["series_url"] or not pc_series.valid_proof(row):
            return None
    specs = pc.parse_specs(soup)
    if not specs:
        return None
    row.update(pc.title_fields(card["title"]))
    quote = pc.listing_price(soup, detail, url)
    if quote:
        row.update(price=quote, price_url=detail, price_checked_at=row["fetched_at"])
    return pc.apply_detail_specs(row, specs)



def catalog_pages(slot):
    """Keep a moving window independent of the s10 popularity ranking."""
    width = PC_CATALOG_PAGES-1
    return [1, *(2 + (slot*width + i) % 159 for i in range(width))]


def _catalog(session, rows, published, focus, deadline, slot, check_live, ranked_ids, visited):
    # Only non-targeted ranking filler can be displaced. No s1 card counts toward the minimum.
    siblings = series_members(rows)
    limit = min(PC_CATALOG_DETAILS, MAX_ROWS - len(siblings) -
                max(MIN_ROWS,sum(bool(r.get("gap_target")) for r in rows)))
    if limit<=0 or deadline-time.monotonic()<75:
        return rows
    seen = ranked_ids | {r["source_product_id"] for r in siblings}
    linked = {i.get("source_urls",{}).get("PConline") for i in published}
    missing = Counter(family[0] for family,targets in focus.items() for _ in targets)
    cards, rejected, series = {}, set(), {}
    stats = Counter()
    for number in catalog_pages(slot):
        if deadline-time.monotonic()<75:
            break
        link = pc.ranking_url((number-1)*pc.PAGE_SIZE, catalog=True)
        check_live()
        try:
            result = _page(session,link,deadline)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (401,403,429):
                return rows
            continue
        except requests.RequestException:
            continue
        if result is None:
            continue
        stats["pages"]+=1
        soup, sha = result
        moment = datetime.now(timezone.utc).isoformat()
        for url,label in pc_series.catalogue_series(soup):
            if url not in series:
                series[url] = dict(url=link,title=label,sha256=sha,checked_at=moment)
            elif series[url] and _name(series[url]["title"])!=_name(label):
                series[url] = None
        for row in pc.parse_ranking_page(soup,number):
            url, title, key = row["source_url"], row["title"], row["source_product_id"]
            match = pc_series._product(url)
            if not match or match[2]!=key or key in seen or not pc_series._key(title):
                continue
            if key in cards:
                old = cards[key]
                if old["source_url"]!=url or _name(old["title"])!=_name(title):
                    rejected.add(key)
                continue
            # Reconstruct an unranked, unpriced observation from the original native card.
            cards[key] = dict(source="PConline", source_product_id=key, source_url=url, title=title,
                              brand=row["brand"], model=title, atomic_source_names=["PConline"],
                              source_category="PConline notebook", gap_target=True, currency="CNY",
                              catalog_proof=dict(url=link, title=title, sha256=sha, checked_at=moment))
    stats["series_seen"] = len(series)
    # Most s1 pages link to whole series. They carry no direct SKU, so
    # require both the native series card and the child's return link.
    choices = []
    for url,proof in series.items():
        if proof is None or url in visited:
            continue
        key = pc_focus.series_priority(proof["title"],focus,missing)
        if key is not None:
            choices.append((key,url))
    for _,url in sorted(choices)[:PC_CATALOG_SERIES]:
        if deadline-time.monotonic()<75:
            break
        check_live()
        try:
            found = _page(session,url,deadline)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (401,403,429):
                return rows
            continue
        except requests.RequestException:
            continue
        if not found:
            continue
        stats["series_opened"]+=1
        observed = datetime.now(timezone.utc).isoformat()
        for card in pc_series.series_cards(found[0],url,found[1]):
            key = card["source_product_id"]
            if key in seen or not pc_series.series_matches(series[url]["title"],card["title"]):
                continue
            if key in cards:
                if cards[key]["source_url"]!=card["source_url"] or _name(cards[key]["title"])!=_name(card["title"]):
                    rejected.add(key)
                continue
            cards[key] = dict(card, catalog_proof=dict(series[url],series_url=url,series_at=observed))
    candidates = []
    for key,card in cards.items():
        if key in rejected or card["source_url"] in linked:
            continue
        priority = pc_focus.hint_priority(card,focus)
        if priority is not None:
            family = pc_focus.family_hint(card)
            candidates.append((priority,-missing[family[0]],family,key))
    stats.update(cards=len(cards),candidates=len(candidates), families=len({c[2] for c in candidates}))
    verified = []
    for *_,key in sorted(candidates)[:limit]:
        if deadline-time.monotonic()<35:
            break
        check_live()
        stats["attempted"]+=1
        try:
            row = _detail(session,cards[key],deadline)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (401,403,429):
                break
            continue
        except requests.RequestException:
            continue
        if row:
            verified.append(row)
    stats["verified"] = len(verified)
    print("PConline catalogue",dict(stats),flush=True)
    room = MAX_ROWS - len(siblings) - len(verified)
    ranked = sorted(rows,key=lambda r:(r.get("gap_target") is not True,r["source_rank"]))[:room]
    # Transport only. This envelope is not a claim that the catalogue items share a series.
    if verified:
        ranked[0]["pc_catalog"] = verified
    ranked[0]["pc_catalog_stats"] = dict(stats)
    return ranked


def collect(session, ranked, published, focus, deadline, *, slot=0, check_live=None):
    """Replace only spare non-targeted filler. Keep >=50 real ranking observations."""
    if len(ranked) < MIN_ROWS or not focus:
        return ranked
    capacity = min(DETAIL_LIMIT, MAX_ROWS - max(MIN_ROWS, sum(r.get("gap_target") is True for r in ranked)))
    if capacity <= 0:
        return ranked
    known = {row.get("source_urls", {}).get("PConline") for row in published}
    seen = {row["source_product_id"] for row in ranked}
    seeds, visited = {}, set()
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

    def finish(refused=False):
        stats.update(seeds=len(seeds), candidates=len(candidates))
        print("PConline series", dict(stats), flush=True)
        room = MAX_ROWS - stats["verified"]
        ordered = sorted(ranked, key=lambda r: (r.get("gap_target") is not True, r["source_rank"]))[:room]
        if check_live is None or refused or len(ordered)<=MIN_ROWS:
            return ordered
        ordered[0]["pc_series_stats"] = dict(stats)
        return _catalog(session, ordered, published, focus, deadline, slot, check_live, seen, visited)

    # Preserve priority for conflicts/defaults and the largest gaps, rotating ties.
    missing = Counter(k[0] for k,targets in focus.items() for _ in targets)
    def cost(pair):
        key = pc_focus.family_hint(pair[1])
        return min(p for p,_ in focus[key]), -missing[key[0]], -len(focus[key])
    options = sorted(seeds.items(),key=cost)
    fixed = options[:SERIES_LIMIT//2]
    rotating = pc_focus._rotate(options[len(fixed):],slot,SERIES_LIMIT-len(fixed))
    for url, seed in (fixed + rotating)[:SERIES_LIMIT]:
        visited.add(url)
        if check_live:
            check_live()
        try:
            page = _page(session, url, deadline)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (401, 403, 429):
                return finish(refused=True)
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
        if check_live:
            check_live()
        try:
            detail = _detail(session, card, deadline)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code in (401, 403, 429):
                return finish(refused=True)
            continue
        except requests.RequestException:
            continue
        if detail:
            seed.setdefault("pc_siblings", []).append(detail)
            stats["verified"] += 1
    return finish()
