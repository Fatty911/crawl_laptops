"""AWS-only, loopback-confined ranking and incremental detail collector."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import time

import requests
import yaml

from scripts import crawl_jd as jd, crawl_pconline as pc, crawl_zol as zol
from scripts.aws_batch import BACKFILL, HOSTS, MAX_ROWS, MIN_ROWS, atomic, check_rows, valid_link
from scripts.crawler_utils import get_html, make_session

PROXY = "http://127.0.0.1:17890"
CONTROL = "http://127.0.0.1:19090"
PROVIDER = "crawler-nodes"
PROBE = ("1.1.1.1", 443)
SOURCES = {"JD": (jd, 4, "https://www.jd.com/"), "ZOL": (zol, 3, zol.RANKING_REFERER),
           "PConline": (pc, 5, pc.BASE_URL + "/notebook/")}


class ProxyError(RuntimeError):
    pass


def check_strategy():
    pid = int(subprocess.check_output(
        ["systemctl", "show", "crawl-cars-mihomo.service", "-p", "MainPID", "--value"], timeout=5))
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
    groups = [g for g in cfg["proxy-groups"] if g.get("name") == "CRAWL"]
    if (cfg.get("mode") != "rule" or cfg.get("mixed-port") != 17890
            or cfg.get("external-controller") != "127.0.0.1:19090"
            or cfg.get("rules") != ["MATCH,CRAWL"] or len(groups) != 1
            or groups[0].get("type") != "load-balance" or groups[0].get("use") != [PROVIDER]
            or groups[0].get("strategy") != "round-robin" or groups[0].get("empty-fallback") != "REJECT"
            or groups[0].get("proxies") or cfg["proxy-providers"][PROVIDER].get("type") != "http"):
        raise ProxyError("required subscription round-robin strategy absent")


def validate_live(config, rules, group, provider):
    members = set(group.get("all", []))
    nodes = {n["name"]: n for n in provider["proxies"]}
    healthy = sum(nodes[name].get("alive") is True for name in members if name in nodes)
    if (config.get("mode") != "rule" or config.get("mixed-port") != 17890
            or [(r["type"], r["proxy"]) for r in rules] != [("Match", "CRAWL")]
            or group.get("type") != "LoadBalance" or group.get("emptyFallback") != "REJECT"
            or not members <= nodes.keys() or healthy < 2
            or members & {"DIRECT", "GLOBAL", "COMPATIBLE", "PASS", "REJECT"}
            or any(nodes[name]["type"].lower() in {"direct", "compatible", "pass", "reject", "selector"}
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


def session_for(referer):
    session = make_session()
    session.trust_env = False
    session.proxies = {"https": PROXY, "http": PROXY}
    # Each ranking/detail opens a new tunnel, so Mihomo advances round-robin.
    session.headers.update({"Connection": "close", "Referer": referer})
    return session


def ranking(source, page, session):
    if source == "JD":
        html, url = get_html(session, jd.sales_url(page), delay=0.35)
        if jd.is_risk_page(html, url):
            raise ValueError("ranking unavailable")
        rows = jd.parse_search_page(html, page)
    else:
        module = SOURCES[source][0]
        target = (zol.RANKING_URL.format(page=page) if module == zol
                  else pc.ranking_url((page - 1) * pc.PAGE_SIZE))
        html, url = get_html(session, target, encoding="gb18030", delay=0.35)
        rows = module.parse_ranking_page(html, page)
    session.headers["Referer"] = url
    return rows


def reuse(row, previous, now):
    """Refresh ranking/price every cycle. Never extend cached detail age on a hit."""
    if (not previous or previous.get("crawl_warning") or not previous.get("evidence")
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


def zol_details(cards, previous, deadline):
    # Bound parallelism and keep one independent HTTP session per worker.
    targets = list(cards.values())
    if not previous:
        targets.extend(discovery(cards))

    def fetch(chunk):
        result = []
        with session_for(zol.RANKING_REFERER) as session:
            for index, card in enumerate(chunk):
                if time.monotonic() >= deadline:
                    break
                if index % 10 == 0:
                    print("ZOL", index, "/", len(chunk), "healthy", check_live(), flush=True)
                now = datetime.now(timezone.utc)
                row = reuse(card, previous.get(card["source_product_id"]), now)
                if row is None:
                    row = zol.enrich_item(session, card, 0.5)
                    row["fetched_at"] = now.isoformat()
                if "discovery_rank" in card:
                    # Archived hints must resolve to their actual current parameter page.
                    key = card["source_product_id"]
                    link = row.get("spec_url", "")
                    if (not valid_link("ZOL", link) or f"/{key}/param.shtml" not in link
                            or not row.get("evidence", {}).get("numeric_keypad")):
                        continue
                result.append(row)
        return result

    with ThreadPoolExecutor(max_workers=4) as pool:
        records = [r for chunk in pool.map(fetch, (targets[i::4] for i in range(4))) for r in chunk]
    records.sort(key=lambda row: row["source_rank"])
    check_rows("ZOL", records)
    print("ZOL", len(records), "snapshot rows", flush=True)
    return records


def collect(source, old, deadline):
    module, pages, referer = SOURCES[source]
    previous = {row["source_product_id"]: row for row in old}
    cards = {}
    with session_for(referer) as session:
        for page in range(1, pages + 1):
            check_live()
            try:
                rows = ranking(source, page, session)
            except requests.RequestException:
                if len(cards) < MIN_ROWS:
                    raise
                break
            if not rows:
                break
            for row in rows:
                if row["source_product_id"] and valid_link(source, row["source_url"]):
                    cards.setdefault(row["source_product_id"], row)
                if len(cards) >= MAX_ROWS:
                    break
            if len(cards) >= MAX_ROWS:
                break
        check_rows(source, list(cards.values()))
        if source == "ZOL":
            return zol_details(cards, previous, deadline)
        records, hits, jd_misses = [], 0, 0
        for key, card in cards.items():
            if len(records) % 10 == 0:
                print(source, "cards", len(cards), "done", len(records), "healthy", check_live(), flush=True)
            if time.monotonic() >= deadline:
                break
            now = datetime.now(timezone.utc)
            row = reuse(card, previous.get(key), now)
            if row is None:
                if module == jd and jd_misses >= 3:
                    row = {**card, **jd.title_spec_fields(card["title"]), "crawl_warning": "ranking_only"}
                else:
                    row = module.enrich_item(session, card, 0.45)
                    if module == jd:
                        warning = row.get("crawl_warning")
                        jd_misses = jd_misses + 1 if warning else 0
                        if warning == "detail_risk_verification":
                            jd_misses = 3
                row["fetched_at"] = now.isoformat()
                if row.get("spec_url") and not valid_link(source, row["spec_url"]):
                    row.pop("spec_url")
            else:
                hits += 1
            records.append(row)
    check_rows(source, records)
    print(source, "rows", len(records), "reused", hits, "warnings",
          sum(bool(r.get("crawl_warning")) for r in records), flush=True)
    return records


def worker(directory, cache):
    check_isolation()
    check_strategy()
    print("Mihomo ready, healthy nodes", check_live(), flush=True)
    old = json.loads(cache.read_bytes()) if cache.exists() else {}
    deadline = time.monotonic() + 3000

    def run(source):
        target = directory / (source + ".json")
        if target.exists():
            check_rows(source, json.loads(target.read_bytes()))
            return
        try:
            records = collect(source, old.get(source, []), deadline)
        except (ValueError, requests.RequestException) as exc:
            print(source, "incomplete", type(exc).__name__, flush=True)
            return
        atomic(target, records)

    with ThreadPoolExecutor(max_workers=len(HOSTS)) as pool:
        list(pool.map(run, HOSTS))
    check_live()


if __name__ == "__main__":
    worker(Path(sys.argv[1]), Path(sys.argv[2]))
