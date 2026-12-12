"""AWS-only, loopback-confined ranking and incremental detail collector."""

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

from scripts import crawl_jd as jd, crawl_pconline as pc, crawl_zol as zol
from scripts.aws_batch import BACKFILL, BEIJING, GAP_DAYS, GAP_START, HOSTS, MAX_ROWS, MIN_ROWS, atomic, check_rows, valid_link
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


def reuse(row, previous, now):
    """Refresh ranking/price every cycle. Never extend cached detail age on a hit."""
    if (not previous or (row["source"] == "PConline" and not row.get("price"))
            or previous.get("crawl_warning") or not previous.get("evidence")
            or any(row.get(k) != previous.get(k) for k in ("source", "source_product_id", "title", "source_url"))):
        return None
    age = now - datetime.fromisoformat(previous["fetched_at"])
    if timedelta(0) <= age < timedelta(days=31):
        return {**previous, **row}
    return None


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


def parallel_details(source, cards, previous, deadline, *, gap=False, pacer):
    # Bound parallelism and keep one independent HTTP session per worker.
    targets = list(cards.values())
    module, _, referer = SOURCES[source]
    if source == "ZOL" and not previous and not gap:
        targets.extend(discovery(cards))

    def fetch(chunk):
        result = []
        with session_for(referer, pacer, deadline) as session:
            for index, card in enumerate(chunk):
                if time.monotonic() >= deadline:
                    break
                if index % 10 == 0:
                    print(source, index, "/", len(chunk), "healthy", check_live(), flush=True)
                row = reuse(card, previous.get(card["source_product_id"]), datetime.now(timezone.utc))
                if row is None:
                    row = module.enrich_item(session, card, 0)
                    row["fetched_at"] = datetime.now(timezone.utc).isoformat()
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
    records.sort(key=lambda row: row["source_rank"])
    if not gap:
        check_rows(source, records)
    print(source, len(records), "snapshot rows", flush=True)
    return records


NON_NOTEBOOK = re.compile(
    r"双肩包|背包|电脑包|公文包|手提包|音箱|无线鼠标|蓝牙鼠标|电脑支架|笔记本支架|"
    r"屏幕挂灯|显示器挂灯|台式机/笔记本通用|盒装深度学习|电脑内胆包|笔记本保护套|键盘膜"
)


def choose_ranked(source, cards, peers, *, gap=False):
    """Keep the head of the native ranking, reserve 30 slots for peer candidates.

    A scheduling match never grants a source link or product eligibility.
    """
    ranked = sorted(cards.values(), key=lambda r: r["source_rank"])
    if not gap and len(ranked) <= MAX_ROWS:
        return ranked
    index = {}
    missing = set()
    families = {}
    linked = set()

    def family(r):
        return normalize_brand(r.get("brand"), r.get("title", "")), canonical_model_family(r)

    for name, rows in peers.items():
        if name == "published":
            for row in rows:
                linked.add(row.get("source_urls", {}).get(source))
                if source not in row["atomic_source_names"]:
                    key = build_identity_key(row)
                    missing.add(key)
                    index.setdefault(key, []).append(row)
                    if gap:
                        families.setdefault(family(row), []).append(row)
            continue
        if gap:
            continue
        if name != source:
            for row in rows:
                if row.get("title") and row.get("source") == name:
                    index.setdefault(build_identity_key(row), []).append(row)
    head = [] if gap else ranked[:MAX_ROWS - 30]
    hints = {"ZOL": zol.title_spec_fields, "PConline": pc.title_fields, "JD": jd.title_spec_fields}
    tail = ranked[len(head):]
    def priority(row):
        if gap and row["source_url"] in linked:
            return (4, row["source_rank"], row["source_rank"])
        probe = {**row, **hints[source](row["title"])}
        cpu = canonical_cpu_identity(probe)
        key = build_identity_key(probe)
        overlap = re.search(r"\d{3,5}h[xsk]?$", cpu) and any(
            compatible_sku(probe, other) for other in index.get(key, []))
        if gap:
            targets = [item for item in index.get(key, []) if overlap and item.get("source_urls")
                       and source not in item["atomic_source_names"] and compatible_sku(probe, item)]
            if targets:
                single = any(len(t["atomic_source_names"]) == 1 for t in targets)
                rank = min(t.get("source_rank") or 10**9 for t in targets)
                return (0 if single else 1, min(rank, row["source_rank"]), row["source_rank"])
            # A title may omit CPU digits. Inspect the native detail page for a
            # plausible peer, but CNB still requires the full variant identity.
            if any(compatible_sku(probe, item) for item in families.get(family(probe), [])):
                return (2, row["source_rank"], row["source_rank"])
            return (3, row["source_rank"], row["source_rank"])
        return (0 if overlap and key in missing else 1 if overlap else 2, row["source_rank"])
    chosen = sorted(tail, key=priority)[:MAX_ROWS - len(head)]
    if gap:
        # Only spend detail requests on potential matches. Keep the genuine
        # ranking observations separate from evidence usable for publication.
        return [dict(row, gap_target=priority(row)[0] < 3) for row in chosen]
    return head + sorted(chosen, key=lambda r: r["source_rank"])


def gap_pages(source, day):
    """Rotate deeper ranking segments; the first page supplies the pagination referer."""
    width = SOURCES[source][1]
    start = 2 + GAP_DAYS.index(day) * width
    return [1, *range(start, start + width)]


def collect(source, old, deadline, peers=None, gap_day=None, pacer=None):
    if pacer is None:
        pacer = RequestPacer()
    module, pages, referer = SOURCES[source]
    previous = {row["source_product_id"]: row for row in old}
    cards = {}
    with session_for(referer, pacer, deadline) as session:
        scan = gap_pages(source, gap_day) if gap_day else range(1, pages + 1)
        for page in scan:
            if time.monotonic() >= deadline:
                break
            check_live()
            try:
                rows = ranking(source, page, session)
            except requests.RequestException:
                if source == "PConline" and page > 1 and time.monotonic() < deadline:
                    continue
                if len(cards) < MIN_ROWS:
                    raise
                break
            if not rows:
                break
            for row in rows:
                if source == "JD" and NON_NOTEBOOK.search(row["title"]):
                    continue
                if row["source_product_id"] and valid_link(source, row["source_url"]):
                    cards.setdefault(row["source_product_id"], row)
            if time.monotonic() >= deadline:
                break
        selected = choose_ranked(source, cards, peers or {}, gap=bool(gap_day))
        print(source, "ranked", len(cards), "selected", len(selected), flush=True)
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
                    row = {**card, **jd.title_spec_fields(card["title"]), "crawl_warning": "ranking_only"}
                else:
                    row = module.enrich_item(session, card, 0)
                    warning = row.get("crawl_warning")
                    jd_misses = jd_misses + 1 if warning else 0
                    if warning == "detail_risk_verification":
                        jd_misses = 3
                row["fetched_at"] = datetime.now(timezone.utc).isoformat()
                if row.get("spec_url") and not valid_link(source, row["spec_url"]):
                    row.pop("spec_url")
            else:
                hits += 1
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
        if (gap_day not in GAP_DAYS or gap_day != now.strftime("%Y%m%d")
                or not GAP_START <= (now.hour, now.minute) < (16, 0) or not old.get("published")):
            raise ValueError("invalid gap worker window or target snapshot")
    deadline = time.monotonic() + COLLECTION_SECONDS
    pacer = RequestPacer()

    def run(source):
        target = directory / (source + ".json")
        if target.exists():
            check_rows(source, json.loads(target.read_bytes()))
            return
        try:
            records = collect(source, old.get(source, []), deadline, old, gap_day, pacer)
            check_rows(source, records)
        except (ValueError, requests.RequestException) as exc:
            print(source, "incomplete", type(exc).__name__, flush=True)
            return
        atomic(target, records)

    with ThreadPoolExecutor(max_workers=len(HOSTS)) as pool:
        list(pool.map(run, HOSTS))
    check_live()


if __name__ == "__main__":
    worker(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:])
