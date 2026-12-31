"""A bounded fresh PConline supplement to an AWS inspection, independent of the gap cursor."""
from datetime import datetime, timezone
import re
import time

import requests

from scripts.aws_batch import BEIJING, GAP_START, check_rows, series_members, PC_SERIES_LIMIT, check_catalog_times
from scripts import pc_focus

PRODUCT = re.compile(r"https://product\.pconline\.com\.cn/notebook/[a-z0-9_-]+/([1-9][0-9]{0,19})\.html")
DENIED = {401, 403, 429}
DETAILS = 24


def current_card(row):
    url = row.get("source_url") or ""
    found = PRODUCT.fullmatch(url)
    return bool(found and "/notebook/series/" not in url and found[1] == row.get("source_product_id"))


def verify(part, day, now=None):
    """Validate the same real ranking minimum and series contract as a scheduled capture."""
    now = now or datetime.now(timezone.utc)
    started = datetime.fromisoformat(part["started"])
    local = started.astimezone(BEIJING)
    if (not started.tzinfo or local.strftime("%Y%m%d") != day or started > now
            or not GAP_START <= (local.hour, local.minute) <= (15, 30)):
        raise ValueError("invalid supplemental window")
    rows = part["rows"]
    check_rows("PConline", rows)
    if len({r["source_rank"] for r in rows}) != len(rows):
        raise ValueError("duplicate supplemental rank")
    children = series_members(rows)
    check_catalog_times(children,started,day,now)
    if (sum(r.get("gap_target") is True for r in rows) > DETAILS
            or len({r["series_url"] for r in rows if r.get("pc_siblings")}) > PC_SERIES_LIMIT):
        raise ValueError("excessive supplemental targets")
    for row in rows:
        if ("series_proof" in row or type(row.get("gap_target")) is not bool
                or not row["gap_target"] and row.get("crawl_warning") != "ranking_only"):
            raise ValueError("invalid supplemental ranking")
        if any(datetime.fromisoformat(c["fetched_at"]) < datetime.fromisoformat(row["fetched_at"])
               for c in row.get("pc_siblings", [])):
            raise ValueError("stale supplemental child")
    for row in rows + children:
        stamp = datetime.fromisoformat(row["fetched_at"])
        if (not current_card(row) or not stamp.tzinfo or not started <= stamp <= now
                or stamp.astimezone(BEIJING).strftime("%Y%m%d") != day or row.get("cache_fallback")
                or row.get("from_cache") or row.get("cached")):
            raise ValueError("invalid supplemental evidence")
        spec = row["source_url"][:-5] + "_detail.html"
        if row.get("spec_url") not in (None, spec):
            raise ValueError("unbound supplemental detail")
        if row.get("price"):
            checked = datetime.fromisoformat(row["price_checked_at"])
            if (not checked.tzinfo or not started <= checked <= stamp
                    or row.get("price_url") not in (row["source_url"], spec)):
                raise ValueError("unbound supplemental quote")
    if not any(r.get("gap_target") and not r.get("crawl_warning") and r.get("spec_url") for r in rows + children):
        raise ValueError("no independent detail page")
    return rows


def pages(history, focus, linked, slot):
    # New observations only. The campaign's period and rotation are not advanced.
    scan = pc_focus.followup_pages([1], history, focus, slot, linked=linked)
    others = sorted({1 + (r["source_rank"]-1)//pc_focus.PAGE_SIZE for r in history
                     if r["source_url"] not in linked and not r.get("crawl_warning")
                     and pc_focus.hint_priority(r, focus) is not None})
    return list(dict.fromkeys(scan + others + [2 + (slot*7+i) % 84 for i in range(12)]))[:21]


def capture(directory, items, pacer, deadline):
    from scripts import aws_collect as worker, pc_siblings
    from scripts.crawler_utils import utc_now
    now = datetime.now(BEIJING)
    day = now.strftime("%Y%m%d")
    if not GAP_START <= (now.hour, now.minute) <= (15, 30):
        raise ValueError("outside supplemental hours")
    slot = now.toordinal()
    history = pc_focus.past_cards(directory.parent.parent/"gaps"/day, day)
    peers = {"published":items, "pc_history":history}
    focus = pc_focus.missing_index(worker.target_priorities(peers))
    linked = {r.get("source_urls", {}).get("PConline") for r in items}
    cards, ranks = {}, set()
    start = utc_now()

    def checked(response, *args, **kwargs):
        if response.status_code in DENIED or 300 <= response.status_code < 400:
            raise requests.HTTPError("refusal or redirect", response=response)

    with worker.session_for(worker.SOURCES["PConline"][2], pacer, deadline) as session:
        worker._pc_gap_transport(session, second_pass=True)
        session.hooks["response"].append(checked)
        for number in pages(history, focus, linked, slot):
            if deadline-time.monotonic() < 280:
                break
            worker.check_live()
            try:
                for card in worker.ranking("PConline", number, session):
                    if (current_card(card) and card["source_product_id"] not in cards
                            and card["source_rank"] not in ranks):
                        cards[card["source_product_id"]] = card
                        ranks.add(card["source_rank"])
            except requests.RequestException as exc:
                if getattr(exc.response, "status_code", None) in DENIED:
                    raise
        ranked = worker.choose_ranked("PConline", cards, peers, gap=True)
        # Prefer uncovered configurations over re-fetching prices for linked ones.
        active = [r for r in ranked if r["gap_target"] and r["source_url"] not in linked][:DETAILS-5]
        active_ids = {r["source_product_id"] for r in active}
        filler = [dict(r, gap_target=False) for r in ranked if r["source_product_id"] not in active_ids]
        selected = pc_focus.series_seeds(active + filler, cards.values(), focus, slot)
        check_rows("PConline", selected)
        rows = []
        for card in selected:
            if card["gap_target"] and deadline-time.monotonic() > 38:
                worker.check_live()
                row = worker._pc_gap_observation(session, card)
                if row.get("crawl_warning") in {f"detail_failed:http_{n}" for n in DENIED}:
                    raise ValueError("detail refused")
                rows.append(row)
            else:
                rows.append(dict(card, gap_target=False, crawl_warning="ranking_only",
                                 fetched_at=datetime.now(timezone.utc).isoformat()))
        worker.check_live()
        rows = pc_siblings.collect(session, rows, items, focus, deadline, slot=slot, check_live=worker.check_live)
    part = dict(started=start, rows=rows)
    verify(part, day)
    print("supplemental ranked", len(cards), "kept", len(rows),
          "targeted", sum(r["gap_target"] for r in rows), "unranked", len(series_members(rows)), flush=True)
    return part
