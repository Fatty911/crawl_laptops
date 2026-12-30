"""AWS-only official catalogues. Reuse the isolated session and the global request clock."""
import heapq
import json
from collections import Counter,defaultdict
from datetime import datetime
from pathlib import Path
import time
from urllib.parse import urlsplit

import requests

from scripts import oem_asus, oem_forecast
from scripts.aws_batch import BEIJING, ENCODING, atomic
from scripts.crawler_utils import utc_now
from scripts.oem_documents import PAGE_LIMIT, BUNDLE_LIMIT, BODY_LIMIT, LIMIT, packet, page
from scripts.oem_evidence import SEEDS, allowed, adapter, _family


def priorities(items):
    """Include all families. Rank disputes, then missing links, ahead of rereads."""
    scores = defaultdict(dict)
    for item in items:
        brand = item.get("brand")
        if brand not in SEEDS or not item.get("title"):
            continue
        family = _family(item["title"],brand)
        if not family:
            continue
        visible = (item.get("dedicated_gpu") is False and (item.get("memory_gb") or 0)>=24
                   and (item.get("storage_gb") or 0)>=1024 and (item.get("brightness") or 350)>=350)
        score = (0 if item.get("conflicts") else 1 if visible and item.get("source_count")==1 else
                 2 if item.get("source_count")==1 else 3)
        scores[brand][family] = min(score, scores[brand].get(family,4))
    return scores


def collect_documents(items, session, deadline, period, producer, check_live, *, slot=0, discovery=None):
    scores = priorities(items)
    if discovery:
        for brand in sorted(discovery.brands):
            scores.setdefault(brand, {})
    pending, seen, refused = [], set(), set()
    stats = Counter()
    outcomes = defaultdict(Counter)
    result = dict(schema=1,period=period,producer=producer,pages=[],outcomes=outcomes)
    def push(order,brand,url):
        if discovery and discovery.cooling(url) and discovery.history[url][3] != "page":
            return
        if allowed(brand,url) and url not in seen:
            heapq.heappush(pending,(order,brand,url))
    for brand in sorted(scores):
        for i,url in enumerate(SEEDS[brand]):
            priority = 0 if i == 0 else 18+i
            if brand == "机械革命" or url.endswith("/for-home/vivobook/"):
                priority = i
            push(priority,brand,url)
    if "华硕" in scores:
        series = oem_asus.family_pages(items,int(period[:4]),slot)
        # Broad discovery resumes at a different class on each pass.
        for i,url in enumerate(series):
            push(4 + i if i<9 else 24+(i+slot*3)%len(series),"华硕",url)
    total = attempted = 0
    retried = set()
    # Keep the normal 24 requests. Only an actually attempted extra candidate
    # can unlock another slot, never a retry or a map entry by itself.
    while deadline-time.monotonic()>40:
        if discovery and not discovery.started and (not pending or pending[0][0]>=3.5 or attempted>=16):
            selected = discovery.plan(session, deadline, check_live, refused, seen)
            for i,(link,(division,kind)) in enumerate(selected.items()):
                push(3.5+i/100,division,link)
        if not pending or attempted >= LIMIT + (len(discovery.trials) if discovery else 0):
            break
        order,brand,url = heapq.heappop(pending)
        host = urlsplit(url).netloc
        if host in refused or url in seen or not allowed(brand,url):
            continue
        if deadline-time.monotonic()<=40:
            break
        if discovery:
            discovery.record(url, "unavailable")
        seen.add(url)
        check_live()
        attempted += 1
        outcomes[brand]["attempted"] += 1
        try:
            with session.get(url,stream=True,timeout=20,allow_redirects=False,
                             headers={"Referer":"https://"+host+"/"}) as response:
                if response.status_code in (401,403,429):
                    refused.add(host)
                    if discovery:
                        discovery.record(url, "denied")
                if response.status_code in (404, 410) and discovery:
                    discovery.record(url, "missing")
                if (response.status_code!=200 or response.url!=url
                        or "text/html" not in response.headers.get("Content-Type","").lower()):
                    stats["unavailable"]+=1
                    outcomes[brand]["unavailable"]+=1
                    continue
                buf = bytearray()
                for part in response.iter_content(65536):
                    buf.extend(part)
                    if len(buf)>PAGE_LIMIT or time.monotonic()>=deadline:
                        break
                if not 0<len(buf)<=PAGE_LIMIT or time.monotonic()>=deadline:
                    continue
        except requests.RequestException as exc:
            stats[type(exc).__name__]+=1
            outcomes[brand]["transport_error"]+=1
            # Only a timeout or a broken stream before a response. No HTTP
            # rejection, certificate problem or redirect authorizes a retry.
            transient = isinstance(exc, requests.Timeout) or (
                isinstance(exc, requests.exceptions.SSLError)
                and "EOF" in str(exc) and "CERTIFICATE" not in str(exc).upper())
            if (transient and exc.response is None and url not in retried and len(retried)<4
                    and brand in {"华硕", "机械革命", "惠普"} and order < 12):
                retried.add(url)
                seen.remove(url)
                push(order+2, brand, url)
            continue
        soup = page(url,buf)
        if soup is None:
            if discovery:
                discovery.record(url, "invalid")
            continue
        if total+len(buf)>BODY_LIMIT:
            break
        entry=packet(url,buf,utc_now())
        if datetime.fromisoformat(entry["checked_at"]).astimezone(BEIJING).strftime("%Y%m%d")!=period:
            break
        result["pages"].append(entry)
        reserve = (512 << 10) if discovery else 4096
        if len(json.dumps(result,**ENCODING).encode()) > BUNDLE_LIMIT-reserve:
            result["pages"].pop()
            break
        total+=len(buf)
        if discovery:
            discovery.record(url, "page")
        # Shared brand sites may host separate product divisions.
        for division in scores:
            if not allowed(division,url):
                continue
            for position,(link,title) in enumerate(adapter(division).discover(division,url,soup)):
                if division=="荣耀" and not (link.endswith("/spec/") or "/shop/product/" in link):
                    continue
                if discovery and url in SEEDS[division]:
                    discovery.observe(division,link)
                label=_family(title,division)
                match=min((v for k,v in scores[division].items()
                           if label and (label==k or k.startswith(label) and k[len(label):].isdigit())),
                          default=5)
                offset=(position+slot*3)%100
                priority = 1+match*5 if match<4 else 25+offset
                if division in ("惠普","机械革命") and match < 4:
                    priority = 2 + min(position, 9) / 10
                if division == "华硕" and "/vivobook/" in link:
                    # Class hints only. The actual model comes from the canonical table.
                    if any(f"无畏{size}" in k and (f"-{size}-" in link or f"s{size}-" in link)
                           for size in (15, 16, 17) for k in scores[division]):
                        priority = 7 + position / 100
                push(priority,division,link)
    if discovery:
        result["discovery"] = discovery.finish()
        print("manufacturer discovery",dict(discovery.metrics),"trials",len(discovery.trials),
              "results",dict(Counter(t[3] for t in discovery.trials.values())),flush=True)
    print("manufacturer pages",len(result["pages"]),"requests",attempted,"outcomes",dict(stats),flush=True)
    return result


def collect_to(directory, items, pacer, deadline, *, extra=None):
    from scripts.aws_collect import check_live, session_for, _pc_gap_transport
    revision=Path(__file__).resolve().parents[1]/"REVISION"
    if not items or not revision.is_file() or (directory/"manufacturer.json").exists():
        return
    now=datetime.now(BEIJING)
    period = now.strftime("%Y%m%d")
    prior = oem_forecast.previous(Path("/var/lib/crawl-laptops"), now.toordinal())
    hints = oem_forecast.live_hints(directory, extra, period)
    discovery = oem_forecast.Discovery(period, items, prior, hints)
    with session_for("https://www.asus.com.cn/",pacer,deadline) as session:
        _pc_gap_transport(session,second_pass=True)
        bundle=collect_documents(items,session,deadline,period,revision.read_text().strip(),
                                 check_live,slot=now.toordinal(),discovery=discovery)
    if bundle["pages"]:
        if extra is not None:
            bundle["pc_supplement"] = extra
            if len(json.dumps(bundle, **ENCODING).encode()) > BUNDLE_LIMIT-4096:
                raise ValueError("combined supplement exceeds private bundle limit")
        atomic(directory/"manufacturer.json",bundle)


def standalone(directory, *, include_pc=False):
    """Explicit supplementary inspection; never advance the scheduled cursors."""
    from scripts.aws_collect import check_live, check_strategy, check_isolation, RequestPacer
    check_isolation()
    check_strategy()
    check_live()
    items=json.loads((directory/"peer-targets.json").read_bytes())
    pacer = RequestPacer()
    extra = None
    if include_pc:
        from scripts.pc_inspection import capture
        try:
            extra = capture(directory, items, pacer, time.monotonic()+965)
        except (requests.RequestException, ValueError) as exc:
            print("PConline supplement incomplete", type(exc).__name__, flush=True)
        check_live()
    collect_to(directory, items, pacer, time.monotonic()+810, extra=extra)
    check_live()
