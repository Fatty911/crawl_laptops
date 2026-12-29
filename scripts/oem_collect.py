"""AWS-only official catalogues. Reuse the isolated session and the global request clock."""
import heapq
import json
from collections import Counter,defaultdict
from datetime import datetime
from pathlib import Path
import time
from urllib.parse import urlsplit

import requests

from scripts import oem_asus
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


def collect_documents(items, session, deadline, period, producer, check_live, *, slot=0):
    scores = priorities(items)
    pending, seen, refused = [], set(), set()
    stats = Counter()
    outcomes = defaultdict(Counter)
    result = dict(schema=1,period=period,producer=producer,pages=[],outcomes=outcomes)
    def push(order,brand,url):
        if allowed(brand,url) and url not in seen:
            heapq.heappush(pending,(order,brand,url))
    for brand in sorted(scores):
        for i,url in enumerate(SEEDS[brand]):
            push(i if i==0 else 18+i,brand,url)
    if "华硕" in scores:
        series = oem_asus.family_pages(items,int(period[:4]))
        # Broad discovery resumes at a different class on each pass.
        for i,url in enumerate(series):
            push(3 + i if i<9 else 24+(i+slot*3)%len(series),"华硕",url)
    total = attempted = 0
    while pending and attempted < LIMIT and deadline-time.monotonic()>40:
        _,brand,url = heapq.heappop(pending)
        host = urlsplit(url).netloc
        if host in refused or url in seen or not allowed(brand,url):
            continue
        seen.add(url)
        check_live()
        attempted += 1
        outcomes[brand]["attempted"] += 1
        try:
            with session.get(url,stream=True,timeout=20,allow_redirects=False,
                             headers={"Referer":"https://"+host+"/"}) as response:
                if response.status_code in (401,403,429):
                    refused.add(host)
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
            continue
        soup = page(url,buf)
        if soup is None:
            continue
        if total+len(buf)>BODY_LIMIT:
            break
        entry=packet(url,buf,utc_now())
        if datetime.fromisoformat(entry["checked_at"]).astimezone(BEIJING).strftime("%Y%m%d")!=period:
            break
        result["pages"].append(entry)
        if len(json.dumps(result,**ENCODING).encode()) > BUNDLE_LIMIT-4096:
            result["pages"].pop()
            break
        total+=len(buf)
        # Shared brand sites may host separate product divisions.
        for division in scores:
            if not allowed(division,url):
                continue
            for position,(link,title) in enumerate(adapter(division).discover(division,url,soup)):
                if division=="荣耀" and not (link.endswith("/spec/") or "/shop/product/" in link):
                    continue
                label=_family(title,division)
                match=min((v for k,v in scores[division].items()
                           if label and (label==k or k.startswith(label) and k[len(label):].isdigit())),
                          default=5)
                offset=(position+slot*3)%100
                push(1+match*5 if match<4 else 25+offset,division,link)
    print("manufacturer pages",len(result["pages"]),"requests",attempted,"outcomes",dict(stats),flush=True)
    return result


def collect_to(directory, items, pacer, deadline):
    from scripts.aws_collect import check_live, session_for, _pc_gap_transport
    revision=Path(__file__).resolve().parents[1]/"REVISION"
    if not items or not revision.is_file() or (directory/"manufacturer.json").exists():
        return
    now=datetime.now(BEIJING)
    with session_for("https://www.asus.com.cn/",pacer,deadline) as session:
        _pc_gap_transport(session,second_pass=True)
        bundle=collect_documents(items,session,deadline,now.strftime("%Y%m%d"),
                                 revision.read_text().strip(),check_live,slot=now.toordinal())
    if bundle["pages"]:
        atomic(directory/"manufacturer.json",bundle)


def standalone(directory):
    """Explicit supplementary inspection; never advance the scheduled cursors."""
    from scripts.aws_collect import check_live, check_strategy, check_isolation, RequestPacer
    check_isolation()
    check_strategy()
    check_live()
    items=json.loads((directory/"peer-targets.json").read_bytes())
    collect_to(directory,items,RequestPacer(),time.monotonic()+480)
    check_live()
