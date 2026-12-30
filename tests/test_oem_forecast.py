"""Forecasts are private routing hints. Real pages must pass the original evidence checks."""
from datetime import datetime, timezone
import json
import time

import pytest
import requests

from scripts import oem_collect as job, oem_documents as docs, oem_forecast as fc, oem_sitemaps as maps
from scripts.aws_batch import atomic, digest
from scripts.oem_storefronts import MR, HP

DAY="20261230"
NOW=datetime(2026,12,30,4,tzinfo=timezone.utc)
URL="https://www.honor.com/cn/laptops/honor-magicbook-pro-16-2027/spec/"
ITEMS=[dict(brand="荣耀",title="荣耀MagicBook Pro 16 2025",source_count=1),
       dict(brand="机械革命",title="机械革命耀世16 Super",source_count=1),
       dict(brand="华硕",title="华硕天选测试",cpu="Ryzen 9",screen_size=16,source_count=1)]


def test_consecutive_year_and_explicit_generation_preserve_edition():
    urls={URL.replace("2027",str(n)):"荣耀" for n in [2025,2026]}
    assert list(fc.learned(urls,2026))==[("year","荣耀",URL)]
    assert not list(fc.learned({**urls,URL:"荣耀"},2026))
    assert not list(fc.learned({URL.replace("2027","2024"):"荣耀",URL.replace("2027","2026"):"荣耀"},2026))
    assert not list(fc.learned({URL.replace("2027","2025"):"荣耀",URL.replace("2027","2026-amd"):"荣耀"},2026))
    links={MR+"products/test-16-gen-"+str(n):"机械革命" for n in (4,5)}
    assert list(fc.learned(links,2026))==[("generation","机械革命",MR+"products/test-16-gen-6")]
    # Screen sizes, unmarked product numbers and random shop IDs aren't version tokens.
    assert not list(fc.learned({MR+"products/test-15":"机械革命", MR+"products/test-16":"机械革命",
        HP+"hp-omen-laptop-xy1234tx-abc12pa.html":"惠普", HP+"hp-omen-laptop-xy1235tx-abc13pa.html":"惠普"},2026))


def test_title_hints_are_vendor_scoped_and_never_interpolate_a_url():
    assert list(fc.from_title("荣耀","荣耀MagicBook Pro 16 2027(新配置)",2026))==[URL]
    assert list(fc.from_title("机械革命","机械革命耀世16 Pro 2027",2026))==[MR+"products/yaoshi16pro2027"]
    for b,n in (("惠普","惠普暗影精灵2027"),("荣耀","荣耀MagicBook Pro 16 2030"),
                ("机械革命","机械革命耀世16 Pro/../2027"),("荣耀","荣耀https://bad.test/"),
                ("荣耀","荣耀MagicBook Pro 16 2027 联名版")):
        assert not list(fc.from_title(b,n,2026))


def test_recent_rankings_are_hints_without_price_or_owner(tmp_path):
    row=dict(source="PConline",brand="荣耀",title="荣耀MagicBook Pro 16 2027",price=999,source_product_id="1",
             fetched_at="2026-12-29T16:01:00Z",crawl_warning="ranking_only")
    rows=[row,dict(row,cache_fallback=True),dict(row,fetched_at="2026-12-29T15:59:00Z"),dict(row,source="JD")]
    assert len(list(fc.live_hints(tmp_path,{"rows":rows},DAY)))==1
    atomic(tmp_path/"PConline.json",rows)
    fresh=list(fc.live_hints(tmp_path,None,DAY))
    assert len(fresh)==1 and set(fresh[0])=={"title","brand","cpu","screen_size"}
    study=fc.Discovery(DAY,ITEMS,None,fresh)
    assert study.plan(None,0,lambda:None,set(),set())[URL]==("荣耀","ranking")


def test_private_history_is_verified_and_backoff_survives_a_year_boundary(tmp_path):
    original=fc.Discovery(DAY,ITEMS)
    for yr in (2025,2026):
        original.observe("荣耀",URL.replace("2027",str(yr)))
    assert original.plan(None,0,lambda:None,set(),set())[URL]==("荣耀","year")
    original.record(URL,"missing")
    packet=dict(period=DAY,discovery=original.finish())
    folder=tmp_path/"manufacturer"/(DAY+"-"+"a"*12+"-"+"b"*12)
    folder.mkdir(parents=True)
    atomic(folder/"manufacturer.json",packet)
    sha=digest((folder/"manufacturer.json").read_bytes())
    atomic(folder/"exchange.json",{"AWS_OEM_SHA256":sha})
    prev=fc.previous(tmp_path,NOW.toordinal()+1)
    assert prev==packet
    assert URL not in fc.Discovery("20261231",ITEMS,prev).plan(None,0,lambda:None,set(),set())
    later=fc.Discovery("20270102",ITEMS,prev)
    assert later.plan(None,0,lambda:None,set(),set())[URL]==("荣耀","revisit")
    later.record(URL,"missing")
    assert fc.Discovery("20270104",ITEMS,{"discovery":later.finish()}).cooling(URL)
    assert not fc.Discovery("20270415",ITEMS,prev).history
    atomic(folder/"exchange.json",{"AWS_OEM_SHA256":"f"*64})
    assert not fc.previous(tmp_path,NOW.toordinal()+1)
    bad={"discovery":{"known":[["荣耀",MR+"products/stray",NOW.toordinal()]],
                      "history":[["荣耀",URL+"?x",NOW.toordinal(),"year","missing",1]]}}
    assert not fc.Discovery(DAY,ITEMS,bad).known and not fc.Discovery(DAY,ITEMS,bad).history


def test_replay_schedules_only_allowed_pages_and_never_confers_identity(monkeypatch):
    index=maps.ROOTS["荣耀"]
    seen=[]
    class Session:
        def get(self,url,**kw):
            assert not kw["allow_redirects"] and url not in seen
            seen.append(url)
            r=requests.Response()
            r.url=url
            r.status_code=200
            r.headers["Content-Type"]="text/html"
            r._content=b"<title>unrelated</title>"
            if url==index:
                r.headers["Content-Type"]="application/xml"
                r._content=("<urlset>"+"".join("<url><loc>"+URL.replace("2027",str(n))+"</loc></url>"
                                                  for n in (2025,2026))+"</urlset>").encode()
            r._content_consumed=True
            return r
    monkeypatch.setattr(job,"utc_now",lambda:"2026-12-30T03:59:00Z")
    study=fc.Discovery(DAY,ITEMS[:1])
    bundle=job.collect_documents(ITEMS[:1],Session(),time.monotonic()+700,DAY,"c"*40,lambda:2,discovery=study)
    assert URL in seen and index in seen
    assert len(seen)<=docs.LIMIT+fc.EXTRA+maps.MAX_MAPS
    assert docs.discovery_stats(bundle)["origins"]["year"]==1
    assert URL not in json.dumps(docs.discovery_stats(bundle))
    assert not docs.extract(bundle,DAY,"c"*40,NOW)[0]
    invalid=dict(bundle["discovery"],trials=[["荣耀","year",URL,"missing"]])
    with pytest.raises(ValueError):
        list(docs.unpack(dict(bundle,discovery=invalid),DAY,"c"*40,NOW))
