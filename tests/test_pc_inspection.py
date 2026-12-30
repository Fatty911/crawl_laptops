"""Fresh ranking and unranked discovery share neither rank nor ownership."""
from copy import deepcopy
from datetime import datetime, timezone
import time

import pytest
import requests

from scripts import aws_collect as worker, pc_inspection as inspection, pc_focus, pc_siblings
from scripts.gap_evidence import attach_links
from scripts.process_aws_batch import apply_pc_supplement

STAMP = "2026-12-30T03:10:00+00:00"
DAY = "20261230"
NOW = datetime(2026,12,30,4,tzinfo=timezone.utc)
ROOT = "https://product.pconline.com.cn/notebook/acer/"
TITLE = "宏碁测试本16(Ultra7 255HX/32GB/1TB/RTX5070Ti)"
HARDWARE = dict(brand="宏碁", cpu="Ultra 7 255HX", gpu="RTX 5070 Ti", dedicated_gpu=True,
                screen_size=16, resolution="2560×1600", refresh_rate=240, memory_gb=32, storage_gb=1024)


def card(n, target=False):
    url=ROOT+str(n)+".html"
    row=dict(source="PConline",source_url=url,source_product_id=str(n),source_rank=n,brand="宏碁",
             title=TITLE,atomic_source_names=["PConline"],gap_target=target,fetched_at=STAMP)
    if not target:
        return dict(row,crawl_warning="ranking_only")
    return dict(row, **HARDWARE, spec_url=url[:-5]+"_detail.html",
                evidence=dict(cpu="Intel Core Ultra 7 255HX",gpu="NVIDIA RTX 5070 Ti",memory_gb="32GB",
                              storage_gb="1TB",pc_model=TITLE[2:]))


def target():
    url="https://detail.zol.com.cn/notebook/index3301.shtml"
    return dict(HARDWARE,title=TITLE,source="ZOL",source_url=url,atomic_source_names=["ZOL"],
                source_urls={"ZOL":url},numeric_keypad=True,keyboard_backlight=True)


def part():
    return dict(started="2026-12-30T03:00:00+00:00",rows=[card(1,True)]+[card(n) for n in range(2,51)])


def test_retry_only_from_new_rankings_and_series_probes_cannot_claim_links():
    focus=pc_focus.missing_index([(target(),1,True)])
    old=dict(card(555),crawl_warning="detail_failed:http_503")
    refused=dict(card(1001),crawl_warning="detail_failed:http_429")
    assert 23 in pc_focus.followup_pages([1,2],[old,refused],focus,0)
    assert 41 not in pc_focus.followup_pages([1,2],[old,refused],focus,0)
    selected=pc_focus.series_seeds([card(2)], [card(1,True)],focus,0)
    assert len(selected)==1 and selected[0]["series_probe"]
    assert not attach_links(dict(items=[target()],sources=["ZOL"]),
                            dict(period=DAY,sources={"PConline":selected}))["added_links"]


def test_supplement_freshness_and_minimum():
    original=part()
    assert len(inspection.verify(original, DAY, NOW))==50
    for patch in (dict(source_rank=2),dict(fetched_at="2026-12-29T01:00:00Z"),dict(source_product_id="54"),
                  dict(spec_url=ROOT+"2_detail.html"),dict(from_cache=True),dict(series_proof={}),
                  dict(price=99,price_url=ROOT+"1.html",price_checked_at="2026-12-29T01:00:00Z")):
        bad=deepcopy(original)
        bad["rows"][0].update(patch)
        with pytest.raises(ValueError):
            inspection.verify(bad, DAY, NOW)
    for rows in (original["rows"][:-1], [card(i,True) for i in range(1,51)], [card(i) for i in range(1,51)]):
        with pytest.raises(ValueError):
            inspection.verify(dict(original,rows=rows),DAY,NOW)


def test_supplement_can_only_add_strict_new_links(monkeypatch):
    monkeypatch.delenv("AWS_OEM_REPLAY_ID",raising=False)
    checked=inspection.verify
    monkeypatch.setattr(inspection,"verify",lambda p,d:checked(p,d,NOW))
    doc=dict(period=DAY,baseline="cnb-data-a",baseline_sha256="a"*64,pc_supplement=part())
    payload=dict(pipeline={"previous_gap":{"total":1}},items=[target()],sources=["ZOL"])
    with pytest.raises(ValueError):
        apply_pc_supplement(payload,doc,"cnb-data-other","a"*64)
    for key in ("refresh_rate","resolution","storage_gb"):
        bad=deepcopy(doc)
        bad["pc_supplement"]["rows"][0][key]=None
        apply_pc_supplement(payload,bad,doc["baseline"],doc["baseline_sha256"])
        assert "PConline" not in payload["items"][0]["source_urls"]
    apply_pc_supplement(payload,doc,doc["baseline"],doc["baseline_sha256"])
    assert payload["pipeline"]["pc_supplement"]["added_links"]=={"PConline":1}
    saved=deepcopy(payload["items"])
    assert saved[0]["source_urls"]["PConline"]==ROOT+"1.html"
    apply_pc_supplement(payload,doc,doc["baseline"],doc["baseline_sha256"])
    assert saved==payload["items"] and payload["pipeline"]["previous_gap"]=={"total":1}


def test_live_inspection_uses_only_fresh_cards_and_stops_on_refusal(tmp_path,monkeypatch):
    from scripts import crawler_utils
    class Frozen(datetime):
        @classmethod
        def now(cls,tz=None):
            return NOW.astimezone(tz)
    monkeypatch.setattr(inspection,"datetime",Frozen)
    monkeypatch.setattr(crawler_utils,"utc_now",lambda:STAMP)
    monkeypatch.setattr(worker,"check_live",lambda:2)
    session=requests.Session()
    monkeypatch.setattr(worker,"session_for",lambda *a:session)
    monkeypatch.setattr(inspection,"pages",lambda *a:[1,2])
    monkeypatch.setattr(pc_siblings,"collect",lambda sess,rows,*args,**kw:rows)
    monkeypatch.setattr(worker,"ranking",lambda source,n,s:[card(k) for k in range(n*25-24,n*25+1)])
    monkeypatch.setattr(worker,"_pc_gap_observation",lambda s,c:card(c["source_rank"],True))
    rows=inspection.capture(tmp_path,[target()],object(),time.monotonic()+500)["rows"]
    assert len(rows)==50 and 0<sum(r["gap_target"] for r in rows)<=inspection.DETAILS
    seen=[]
    def denied(source,n,s):
        seen.append(n)
        r=requests.Response()
        r.status_code=429
        s.hooks["response"][-1](r)
    monkeypatch.setattr(worker,"ranking",denied)
    with pytest.raises(requests.HTTPError):
        inspection.capture(tmp_path,[target()],object(),time.monotonic()+500)
    assert seen==[1]
