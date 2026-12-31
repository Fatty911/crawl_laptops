"""AWS-only, loopback-confined ranking and incremental detail collector."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import random
import re
import socket
import stat
import subprocess
import sys
from threading import Lock
import time

import requests
import yaml

from scripts import crawl_jd as jd, crawl_pconline as pc, crawl_zol as zol, pc_focus
from scripts.aws_batch import (BACKFILL, BEIJING, GAP_START, HOSTS, MAX_ROWS, MIN_ROWS,
                               atomic, check_rows, gap_slot, valid_link)
from scripts.aws_mihomo import CONTROLLER, MIXED_PORT, POOL, PROVIDER, UNIT, TYPES, config
from scripts.crawler_utils import get_html, make_session
from scripts.merge_data import (build_identity_key, canonical_cpu_identity, canonical_model_family,
                                compatible_sku, normalize_brand)

PROXY = f"http://127.0.0.1:{MIXED_PORT}"
CONTROL = "http://" + CONTROLLER
PROBE = ("1.1.1.1", 443)
SOURCES = {"JD": (jd, 6, "https://www.jd.com/"), "ZOL": (zol, 6, zol.RANKING_REFERER),
           "PConline": (pc, 12, pc.BASE_URL + "/notebook/")}
REQUEST_INTERVAL = (5.0, 10.0)
COLLECTION_SECONDS = 66 * 60
SOURCE_SECONDS = {"JD": 45 * 60, "PConline": 62 * 60, "ZOL": 65 * 60}
TRANSIENT_DETAIL = {"Timeout", "ReadTimeout", "ConnectTimeout", "ConnectionError",
                    "http_429", "http_500", "http_502", "http_503", "http_504"}


class ProxyError(RuntimeError):
    pass


def check_strategy():
    pid = int(subprocess.check_output(
        ["systemctl", "show", UNIT, "-p", "MainPID", "--value"], timeout=5))
    args = (Path("/proc") / str(pid) / "cmdline").read_bytes().split(b"\0")
    flags = [i for i, arg in enumerate(args) if arg in (b"-f", b"--config")]
    if len(flags) != 1:
        raise ProxyError("unknown Mihomo configuration")
    path = Path(os.fsdecode(args[flags[0] + 1]))
    info = path.lstat()
    if (not path.is_absolute() or not stat.S_ISREG(info.st_mode) or info.st_uid
            or info.st_mode & 0o022 or info.st_size > 1024 * 1024):
        raise ProxyError("untrusted Mihomo configuration")
    try:
        cfg = yaml.safe_load(path.read_bytes())
    except yaml.YAMLError:
        raise ProxyError("unreadable Mihomo configuration") from None
    if path != POOL / "config.yaml" or cfg != config():
        raise ProxyError("required subscription round-robin strategy absent")


def validate_live(config, rules, group, provider):
    members = set(group.get("all", []))
    nodes = {n["name"]: n for n in provider["proxies"]}
    healthy = sum(node.get("alive") is True and bool(node.get("history"))
                  and node["history"][-1].get("delay", 0) > 0
                  for name, node in nodes.items() if name in members)
    if (config.get("mode") != "rule" or config.get("mixed-port") != MIXED_PORT
            or [(r["type"], r["proxy"]) for r in rules] != [("Match", "CRAWL")]
            or group.get("type") != "LoadBalance" or group.get("emptyFallback") != "REJECT"
            or not members <= nodes.keys() or healthy < 2
            or members & {"DIRECT", "GLOBAL", "COMPATIBLE", "PASS", "REJECT"}
            or any(nodes[name]["type"].lower() not in TYPES | {"shadowsocks", "shadowsocksr"}
                   for name in members)):
        raise ProxyError("no verified rotating subscription pool")
    return healthy


def check_live():
    with requests.Session() as control:
        control.trust_env = False

        def read(path):
            response = control.get(CONTROL + path, timeout=4, allow_redirects=False)
            response.raise_for_status()
            return response.json()

        return validate_live(read("/configs"), read("/rules")["rules"], read("/proxies/CRAWL"),
                             read("/providers/proxies/" + PROVIDER))


def check_isolation():
    try:
        with socket.create_connection(PROBE, timeout=2):
            raise ProxyError("direct network is reachable from collector")
    except TimeoutError:
        return
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES):
            raise


def session_for(referer, pacer=None, deadline=None):
    def before_request():
        if not pacer.wait(deadline):
            raise requests.Timeout("collection time budget exhausted")

    before_request.deadline = deadline
    session = make_session(before_request=before_request if pacer else None)
    session.trust_env = False
    session.proxies = {"https": PROXY, "http": PROXY}
    # Each ranking/detail opens a new tunnel, so Mihomo advances round-robin.
    session.headers.update({"Connection": "close", "Referer": referer})
    return session


def ranking(source, page, session):
    if source == "JD":
        html, url = get_html(session, jd.sales_url(page))
        if jd.is_risk_page(html, url):
            raise ValueError("ranking unavailable")
        rows = jd.parse_search_page(html, page)
    else:
        module = SOURCES[source][0]
        target = (zol.RANKING_URL.format(page=page) if module == zol
                  else pc.ranking_url((page - 1) * pc.PAGE_SIZE))
        html, url = get_html(session, target, encoding="gb18030")
        rows = module.parse_ranking_page(html, page)
    session.headers["Referer"] = url
    for row in rows:
        if row.get("price"):
            row.update(price_url=row["source_url"], price_checked_at=datetime.now(timezone.utc).isoformat())
    return rows


def recent_quote(row, now):
    if type(row.get("price")) not in (int, float) or not 0 < row["price"] < 1_000_000:
        return False
    try:
        age = now - datetime.fromisoformat(row.get("price_checked_at"))
    except (TypeError, ValueError):
        return False
    return timedelta(0) <= age < timedelta(days=30)


def reuse(row, previous, now, *, fallback=False):
    """Refresh ranking/price every cycle. Never extend cached detail age on a hit."""
    if (not previous or previous.get("crawl_warning") or not previous.get("evidence")
            or any(row.get(k) != previous.get(k) for k in ("source", "source_product_id", "title", "source_url"))):
        return None
    try:
        age = now - datetime.fromisoformat(previous.get("fetched_at"))
    except (TypeError, ValueError):
        return None
    if not timedelta(0) <= age < timedelta(days=31):
        return None
    if not fallback and (row.get("refresh_detail") or previous.get("cache_fallback")
                         or (not row.get("price") and not recent_quote(previous, now))):
        return None
    detail = dict(previous)
    # A rank without a quote cannot turn an older price into a new observation.
    for field in ("price", "price_url", "price_checked_at", "historical_price", "cache_fallback"):
        detail.pop(field, None)
    return {**detail, **row, "fetched_at": previous["fetched_at"]}


def observe(module, session, card, previous):
    # enrich_item mutates its argument. Never overlay failed detail fields on a cache hit.
    result = module.enrich_item(session, dict(card), 0)
    now = datetime.now(timezone.utc)
    result["fetched_at"] = now.isoformat()
    warning = result.get("crawl_warning", "")
    if warning.startswith("detail_failed:") and warning.split(":", 1)[1] in TRANSIENT_DETAIL:
        cached = reuse(card, previous, now, fallback=True)
        if cached is not None:
            return dict(cached, cache_fallback=warning)
    return result


def discovery(cards, path=Path("crawl_state/zol/items.jsonl")):
    """One-time catch-up beyond the last archived ZOL detail rank (2193)."""
    targets = []
    for line in path.read_bytes().splitlines():
        row = json.loads(line)
        if row["source_rank"] <= 2193 or row["source_product_id"] in cards:
            continue
        if not re.search(r"\d{3,5}H(?:X|K|S)?\b", row["title"], re.I):
            continue
        if not valid_link("ZOL", row["source_url"]):
            continue
        # Discovery is not a current price observation.
        row["price"] = None
        row["discovery_rank"] = row["source_rank"]
        targets.append(row)
    targets.sort(key=lambda r: not re.search(r"16|17|18|9000|战神|暗影|天选|游戏", r["title"].split("(")[0]))
    return targets[:BACKFILL]


class RequestPacer:
    """Space starts across all sources, leaving requests themselves concurrent."""

    def __init__(self):
        self.lock = Lock()
        self.next_start = 0.0

    def wait(self, deadline):
        with self.lock:
            now = time.monotonic()
            if max(now, self.next_start) >= deadline:
                return False
            if self.next_start > now:
                time.sleep(self.next_start - now)
                now = time.monotonic()
                if now >= deadline:
                    return False
            self.next_start = now + random.uniform(*REQUEST_INTERVAL)
            return True


_PC_RETRY_LIMIT = 8
_PC_RETRY_WARNINGS = frozenset({"detail_failed:ProxyError", "detail_failed:ConnectTimeout",
                               "detail_failed:ReadTimeout"})


def _pc_gap_transport(session, *, second_pass=False):
    # Preserve the normal connection budget on first contact. A HTTP reply,
    # including a refusal or Retry-After, must not be resent by the adapter.
    connections = 0 if second_pass else 3
    for adapter in set(session.adapters.values()):
        adapter.max_retries = adapter.max_retries.new(
            total=connections, connect=connections, read=False, status=0, redirect=0,
            other=0, status_forcelist=(), respect_retry_after_header=False)


def _pc_gap_observation(session, card):
    from copy import deepcopy

    # No failed detail fields or cached observations may seed a new attempt.
    row = observe(pc, session, deepcopy(card), None)
    if row.get("cache_fallback") or any(row.get(k) != card.get(k) for k in (
            "source", "source_product_id", "source_url", "source_rank", "atomic_source_names", "title", "gap_target")):
        return dict(card, crawl_warning="detail_identity_mismatch", fetched_at=row["fetched_at"])
    return row


def _finish_pc_gap(cards, records, referer, deadline, pacer):
    # The worker pool interleaves targets. Iterate the original prioritized
    # listing order and replace in place by native ID, never by worker order.
    by_id = {row["source_product_id"]: row for row in records}
    retries = []
    skipped = 0
    for card in cards.values():
        key = card["source_product_id"]
        row = by_id.get(key)
        if row is None:
            # A deadline may stop a worker before it reaches this real card.
            by_id[key] = dict(card, gap_target=False, crawl_warning="ranking_only",
                              fetched_at=datetime.now(timezone.utc).isoformat())
            skipped += 1
        elif (card.get("gap_target") is True and row.get("gap_target") is True
              and not row.get("cache_fallback") and row.get("crawl_warning") in _PC_RETRY_WARNINGS):
            retries.append(card)

    attempted = recovered = 0
    if retries and time.monotonic() < deadline:
        with session_for(referer, pacer, deadline) as session:
            _pc_gap_transport(session, second_pass=True)
            for card in retries[:_PC_RETRY_LIMIT]:
                # Leave room for the detail request's 25-second timeout. The
                # shared pacer still validates every actual send and redirect.
                if max(time.monotonic(), getattr(pacer, "next_start", 0)) + 25 >= deadline:
                    break
                key = card["source_product_id"]
                fresh = _pc_gap_observation(session, card)
                attempted += 1
                by_id[key] = dict(fresh, detail_retry=by_id[key]["crawl_warning"])
                recovered += int(not fresh.get("crawl_warning"))
    stats = dict(eligible=len(retries), attempted=attempted, recovered=recovered,
                 deferred=len(retries) - attempted, ranking_only=skipped)
    print("PConline gap detail retry", json.dumps(stats, sort_keys=True), flush=True)
    return list(by_id.values())


def parallel_details(source, cards, previous, deadline, *, gap=False, pacer):
    # Bound parallelism and keep one independent HTTP session per worker.
    targets = list(cards.values())
    module, _, referer = SOURCES[source]
    pc_gap = gap and source == "PConline"
    if source == "ZOL" and not previous and not gap:
        targets.extend(discovery(cards))

    def fetch(chunk):
        result = []
        with session_for(referer, pacer, deadline) as session:
            if pc_gap:
                _pc_gap_transport(session)
            for index, card in enumerate(chunk):
                if time.monotonic() >= deadline:
                    break
                if pc_gap and card.get("gap_target") is not True:
                    continue
                if index % 10 == 0:
                    print(source, index, "/", len(chunk), "healthy", check_live(), flush=True)
                if pc_gap:
                    result.append(_pc_gap_observation(session, card))
                    continue
                prior = previous.get(card["source_product_id"])
                row = reuse(card, prior, datetime.now(timezone.utc)) or observe(module, session, card, prior)
                if "discovery_rank" in card:
                    # Archived hints must resolve to their actual current parameter page.
                    key = card["source_product_id"]
                    link = row.get("spec_url", "")
                    if (not valid_link("ZOL", link) or f"/{key}/param.shtml" not in link
                            or not row.get("evidence", {}).get("numeric_keypad")):
                        continue
                result.append(row)
        return result

    workers = 4 if source == "ZOL" else 2
    with ThreadPoolExecutor(max_workers=workers) as pool:
        records = [r for chunk in pool.map(fetch, (targets[i::workers] for i in range(workers))) for r in chunk]
    if pc_gap:
        records = _finish_pc_gap(cards, records, referer, deadline, pacer)
    records.sort(key=lambda row: row["source_rank"])
    if not gap:
        check_rows(source, records)
    print(source, len(records), "snapshot rows", flush=True)
    return records


NON_NOTEBOOK = re.compile(
    r"双肩包|背包|电脑包|公文包|手提包|音箱|无线鼠标|蓝牙鼠标|电脑支架|笔记本支架|"
    r"屏幕挂灯|显示器挂灯|台式机/笔记本通用|盒装深度学习|电脑内胆包|笔记本保护套|键盘膜"
)


def display_number(value, *, brightness=False):
    """Legacy releases can contain strings such as '350 nit', just like the page filters."""
    if type(value) in (float, int):
        return value
    text = str(value or "").strip()
    if brightness:
        text = re.sub(r"\s*(?:nits?|尼特|cd/m[²2])$", "", text, flags=re.I)
    return float(text) if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text) else None


def target_priorities(peers, *, increment=False):
    """Assign work from verified results and private unresolved observations, never grant eligibility."""
    config = Path(__file__).resolve().parents[1] / "config/filter_conditions.json"
    defaults = json.loads(config.read_bytes())["defaults"]
    now = datetime.now(timezone.utc)
    published_urls = set()
    for row in peers.get("published", ()):
        published_urls.update(row.get("source_urls", {}).values())
        single = len(row["atomic_source_names"]) == 1
        brightness = display_number(row.get("brightness"), brightness=True)
        visible = ((not defaults["hide_dedicated_gpu"] or row.get("dedicated_gpu") is False)
                   and (display_number(row.get("memory_gb")) or 0) >= defaults["memory_min_gb"]
                   and (display_number(row.get("storage_gb")) or 0) >= defaults["storage_min_gb"]
                   and (brightness is None or brightness >= defaults["brightness_min_nits"]))
        disputed = row.get("gpu_conflict") or row.get("conflicts")
        incomplete = (not recent_quote(row, now) or brightness is None or not row.get("gpu")
                      or row.get("keyboard_unverified_sources") or row.get("multi_verified") is False and not single)
        priority = (0 if disputed else 1 if visible and single else 2 if visible and incomplete
                    else 3 if single else 4)
        yield row, priority, bool(disputed or incomplete)
    # A rejected observation is absent from the public site. Retain private source-local
    # hints only, so its original listing can be rechecked on the next increment.
    if not increment:
        return
    for source in HOSTS:
        for row in peers.get(source, ()):
            if (row.get("source") == source and row.get("source_url") not in published_urls
                    and row.get("title") and not row.get("crawl_warning")
                    and (row.get("conflicts") or row.get("gpu_conflict")
                         or any(row.get(k) is None for k in ("numeric_keypad", "keyboard_backlight"))
                         and re.search(r"\d{3,5}h[xsk]?$", canonical_cpu_identity(row)))):
                yield row, 0, True


def choose_ranked(source, cards, peers, *, gap=False):
    """Rank only current, real cards. A scheduling match never grants a link or evidence."""
    ranked = sorted(cards.values(), key=lambda r: r["source_rank"])
    index, families, refresh = {}, {}, {}
    pc_gap = gap and source == "PConline"
    pc_missing = pc_focus.missing_index(target_priorities(peers)) if pc_gap else {}
    missing_counts = Counter(k[0] for k,targets in pc_missing.items() for _ in targets)
    known = {r.get("source_urls", {}).get(source) for r in peers.get("published", ())} - {None}
    seen = {r.get("source_url") for r in peers.get("pc_history", ())} if pc_gap else set()

    def family(r):
        return normalize_brand(r.get("brand"), r.get("title", "")), canonical_model_family(r)

    for row, order, needs_detail in target_priorities(peers, increment=not gap):
        url = row.get("source_urls", {}).get(source)
        if not url and row.get("source") == source:
            url = row.get("source_url")
        if url:
            if needs_detail:
                refresh[url] = min(order, refresh.get(url, 9))
        elif (not gap or row.get("source_urls")) and source not in row.get("atomic_source_names", ()):
            index.setdefault(build_identity_key(row), []).append((order, row))
            families.setdefault(family(row), []).append(row)
    if not gap:
        for name, rows in peers.items():
            if name in HOSTS and name != source:
                for row in rows:
                    if row.get("title") and row.get("source") == name:
                        index.setdefault(build_identity_key(row), []).append((6, row))
    hints = {"ZOL": zol.title_spec_fields, "PConline": pc.title_fields, "JD": jd.title_spec_fields}

    def priority(row):
        if row.get("source_url") in refresh:
            return (refresh[row["source_url"]], row["source_rank"], row["source_rank"])
        if pc_gap:
            # Do not route rejected hints back through a more permissive
            # family-only fallback. Existing URLs can only be refreshes.
            url = row.get("source_url")
            hint = None if url in known else pc_focus.hint_priority(row, pc_missing)
            if hint is not None:
                return (hint, -missing_counts[pc_focus.family_hint(row)[0]], row["source_rank"])
            return (7, int(url in known or url in seen), row["source_rank"])
        probe = {**row, **hints[source](row["title"])}
        cpu = canonical_cpu_identity(probe)
        if re.search(r"\d{3,5}h[xsk]?$", cpu):
            targets = [(level, min(row["source_rank"], item.get("source_rank") or 10**9))
                       for level, item in index.get(build_identity_key(probe), []) if compatible_sku(probe, item)]
            if targets:
                return (*min(targets), row["source_rank"])
        # A title without the CPU can still warrant a detail request. Never
        # attach the URL on this clue alone.
        related = gap and any(compatible_sku(probe, item) for item in families.get(family(probe), []))
        return (5 if related else 7, row["source_rank"], row["source_rank"])

    # Preserve the first 90 native selections on increments, but execute known
    # gaps first, even on a short ranking or if the source budget runs out.
    head = 0 if gap else MAX_ROWS - 30
    scored = [(priority(row), row) for row in ranked]
    selected = scored[:head] + sorted(scored[head:], key=lambda pair: pair[0])[:MAX_ROWS - head]
    if gap:
        selected.sort(key=lambda pair: pair[0])
        return [dict(row, gap_target=score[0] < 6) for score, row in selected]
    selected.sort(key=lambda pair: pair[1]["source_rank"])
    return [dict(row, refresh_detail=True, detail_priority=score[0]) if score[0] < 6 else row
            for score, row in selected]


def gap_pages(source, day, peers=None):
    """Use some of the rotating window to revisit pages with high-priority native gaps."""
    width = SOURCES[source][1]
    slot = gap_slot(day)
    if slot is None:
        raise ValueError("invalid gap day")
    start = 2 + slot % 7 * width
    wanted = []
    if peers:
        page_size = {"ZOL": 48, "JD": 60, "PConline": pc.PAGE_SIZE}[source]
        for row, order, refresh in target_priorities(peers):
            rank = row.get("source_ranks", {}).get(source)
            if rank is None and row.get("source") == source:
                rank = row.get("source_rank")
            if refresh and type(rank) is int and rank > page_size:
                wanted.append((order, 1 + (rank - 1) // page_size))
    if source == "PConline" and peers:
        normal = [1, *range(start, start + width)]
        needed = pc_focus.missing_index(target_priorities(peers))
        linked = {r.get("source_urls", {}).get(source) for r in peers.get("published", ())} - {None}
        return pc_focus.followup_pages(normal, peers.get("pc_history", ()), needed, slot,
                                       refresh=wanted, linked=linked)
    # Rotate the priority pages as well, so a permanently missing quote on a
    # popular model cannot keep lower-ranked matching configurations out.
    limit = width // 2
    high = list(dict.fromkeys(page for priority, page in sorted(wanted) if priority <= 2))
    offset = slot * limit % max(1, len(high))
    ordered = high[offset:] + high[:offset] + [page for _, page in sorted(wanted)]
    focus = list(dict.fromkeys(ordered))[:limit]
    return list(dict.fromkeys([1, *focus, *range(start, start + width)]))[:width + 1]


def collect(source, old, deadline, peers=None, gap_day=None, pacer=None):
    if pacer is None:
        pacer = RequestPacer()
    module, pages, referer = SOURCES[source]
    previous = {row["source_product_id"]: row for row in old}
    cards = {}
    with session_for(referer, pacer, deadline) as session:
        scan = gap_pages(source, gap_day, peers) if gap_day else range(1, pages + 1)
        if source == "PConline" and gap_day:
            _pc_gap_transport(session)
        observed_pages = []
        for number, page in enumerate(scan):
            # Leave time for real detail pages. Extra discovery is optional.
            if gap_day and source == "PConline" and number >= pages + 1 and deadline - time.monotonic() < 900:
                break
            if time.monotonic() >= deadline:
                break
            check_live()
            try:
                rows = ranking(source, page, session)
            except requests.RequestException as exc:
                status = getattr(exc.response, "status_code", None)
                if source == "PConline":
                    if status in (401, 403, 429):
                        raise
                    transient = isinstance(exc, (requests.exceptions.ProxyError, requests.Timeout))
                    if time.monotonic() < deadline and (page > 1 or (gap_day and transient)):
                        continue
                if len(cards) < MIN_ROWS:
                    raise
                break
            if not rows:
                if gap_day and page > 1:
                    continue
                break
            observed_pages.append(page)
            for row in rows:
                if source == "JD" and NON_NOTEBOOK.search(row["title"]):
                    continue
                if row["source_product_id"] and valid_link(source, row["source_url"]):
                    cards.setdefault(row["source_product_id"], row)
            if time.monotonic() >= deadline:
                break
        if gap_day and source == "PConline":
            print("PConline gap pages", json.dumps({"planned": scan, "nonempty": observed_pages,
                                                    "distinct_cards": len(cards)}), flush=True)
        selected = choose_ranked(source, cards, peers or {}, gap=bool(gap_day))
        if source == "PConline" and gap_day and peers:
            selected = pc_focus.series_seeds(selected, cards.values(),
                pc_focus.missing_index(target_priorities(peers)), gap_slot(gap_day) or 0)
        print(source, "ranked", len(cards), "selected", len(selected), flush=True)
        if not gap_day:
            selected.sort(key=lambda row: row.get("detail_priority", 7))
            for row in selected:
                row.pop("detail_priority", None)
        cards = {r["source_product_id"]: r for r in selected}
        check_rows(source, list(cards.values()))
        observed = []
        if gap_day:
            stamp = datetime.now(timezone.utc).isoformat()
            observed = [dict(r, fetched_at=stamp, crawl_warning="ranking_only") for r in selected
                        if not r["gap_target"]]
            cards = {k: row for k, row in cards.items() if row["gap_target"]}
            previous = {}
            print(source, "gap detail targets", len(cards), flush=True)
        if module != jd:
            details = parallel_details(source, cards, previous, deadline, gap=bool(gap_day), pacer=pacer)
            for row in details:
                row.pop("refresh_detail", None)
            if source == "PConline" and gap_day and peers and peers.get("published"):
                from scripts.pc_siblings import collect as collect_siblings

                # The enclosing ranking session uses the same isolation and pacer.
                # Optional series reads get a single attempt per URL.
                _pc_gap_transport(session, second_pass=True)
                focus = pc_focus.missing_index(target_priorities(peers))
                return collect_siblings(session, details + observed, peers["published"], focus, deadline,
                                        slot=gap_slot(gap_day) or 0, check_live=check_live)
            return details + observed
        records, hits, jd_misses = [], 0, 0
        for key, card in cards.items():
            if len(records) % 10 == 0:
                print(source, "cards", len(cards), "done", len(records), "healthy", check_live(), flush=True)
            if time.monotonic() >= deadline:
                break
            now = datetime.now(timezone.utc)
            row = reuse(card, previous.get(key), now)
            if row is None:
                if jd_misses >= 3:
                    row = {**card, **jd.title_spec_fields(card["title"]), "crawl_warning": "ranking_only",
                           "fetched_at": now.isoformat()}
                else:
                    row = observe(module, session, card, previous.get(key))
                    warning = row.get("crawl_warning") or row.get("cache_fallback")
                    jd_misses = jd_misses + 1 if warning else 0
                    if warning in {"detail_risk_verification", "detail_failed:http_403", "detail_failed:http_401"}:
                        jd_misses = 3
                if row.get("spec_url") and not valid_link(source, row["spec_url"]):
                    row.pop("spec_url")
            else:
                hits += 1
            row.pop("refresh_detail", None)
            records.append(row)
    records.extend(observed)
    check_rows(source, records)
    print(source, "rows", len(records), "reused", hits, "warnings",
          sum(bool(r.get("crawl_warning")) for r in records), flush=True)
    return records


def worker(directory, cache, gap_day=None):
    check_isolation()
    check_strategy()
    print("Mihomo ready, healthy nodes", check_live(), flush=True)
    old = json.loads(cache.read_bytes()) if cache.exists() else {}
    targets = directory / "peer-targets.json"
    if targets.exists():
        old["published"] = json.loads(targets.read_bytes())
    if gap_day:
        now = datetime.now(BEIJING)
        if (gap_slot(gap_day) is None or gap_day != now.strftime("%Y%m%d")
                or not GAP_START <= (now.hour, now.minute) < (16, 0) or not old.get("published")):
            raise ValueError("invalid gap worker window or target snapshot")
        old["pc_history"] = pc_focus.past_cards(directory, gap_day)
    deadline = time.monotonic() + COLLECTION_SECONDS
    pacer = RequestPacer()

    def run(source):
        target = directory / (source + ".json")
        if target.exists():
            check_rows(source, json.loads(target.read_bytes()))
            return
        try:
            stop = min(deadline, time.monotonic() + SOURCE_SECONDS[source])
            records = collect(source, old.get(source, []), stop, old, gap_day, pacer)
            check_rows(source, records)
        except (ValueError, requests.RequestException) as exc:
            print(source, "incomplete", type(exc).__name__, flush=True)
            return
        atomic(target, records)

    with ThreadPoolExecutor(max_workers=len(HOSTS)) as pool:
        list(pool.map(run, HOSTS))
    check_live()
    # The optional official catalogue shares the source pacer and deadline.
    # It neither replaces a ranking observation nor counts as a product source.
    if old.get("published") and time.monotonic() + 40 < deadline:
        from scripts.oem_collect import collect_to
        collect_to(directory, old["published"], pacer, deadline)
        check_live()


if __name__ == "__main__":
    if sys.argv[3:] in (["--manufacturer"], ["--supplement"]):
        from scripts.oem_collect import standalone
        standalone(Path(sys.argv[1]), include_pc=sys.argv[3] == "--supplement")
    else:
        worker(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:])
