"""Only native, fresh and independently matched series observations can add coverage."""
from copy import deepcopy
from html import escape
import json
import time

import pytest
import requests

from scripts.aws_batch import check_batch, digest, series_members
from scripts.gap_evidence import attach_links
from scripts.pc_focus import missing_index
from scripts.pc_siblings import collect
from scripts.pc_reviewed import observations
from scripts.recover_pc_evidence import reviewed_rows

PC = "PConline"
ROOT = "https://product.pconline.com.cn/notebook"
SERIES = ROOT + "/series/445796.html"
FIRST = "华硕天选6 Pro 酷睿版(酷睿Ultra9 275HX/16GB/1TB/RTX5060/2.5K/165Hz)"
NOW = "2026-12-27T06:02:30+00:00"


def example():
    return next(f for f in observations().values() if f["url"].endswith("/2645800.html"))


def ranked(n=120):
    rows = []
    for k in range(1, n+1):
        url = ROOT + f"/asus/{k}.html"
        rows.append(dict(title=FIRST, source=PC, source_product_id=str(k), source_rank=k,
                         source_url=url, spec_url=url[:-5] + "_detail.html", atomic_source_names=[PC],
                         brand="华硕", gap_target=k == 1, series_url=SERIES, fetched_at=NOW))
    return rows


def target():
    title = "华硕天选6 Pro 酷睿版(U9-275HX/32GB/1TB/RTX5060)"
    return dict(title=title, model=title, brand="华硕", source="ZOL", source_count=1,
                source_urls={"ZOL": "https://detail.zol.com.cn/notebook/index2140022.shtml"},
                atomic_source_names=["ZOL"], cpu="Ultra 9 275HX", gpu="NVIDIA GeForce RTX5060",
                memory_gb=32, storage_gb=1024, screen_size=16, refresh_rate=165,
                resolution="2560×1600", dedicated_gpu=True, numeric_keypad=True, keyboard_backlight=True)


class Source:
    def __init__(self, *, status=200, backlink=SERIES, changed_title=False):
        self.requests = []
        self.status = status
        self.backlink = backlink
        self.changed_title = changed_title

    def get(self, url, **kw):
        assert kw["allow_redirects"] is False and kw["timeout"] <= 25
        self.requests.append(url)
        fact = example()
        res = requests.Response()
        res.url, res.status_code = url, self.status
        if url == SERIES:
            html = f'<a class="product-meta__title" href="/notebook/asus/1.html">{FIRST}</a>'
            html += f'<a class="series-core-diff__prod-name" href="{fact["url"]}">{fact["series_proof"]["title"]}</a>'
        else:
            assert url == fact["url"][:-5]+"_detail.html"
            name = FIRST if self.changed_title else fact["title"]
            html = f'<title>{name}参数_详情</title><a class="fc-gray" href="{self.backlink}">共 14 款，查看全部型号</a>'
            html += "<table>" + "".join(f"<tr><th>{k}</th><td>{escape(v)}</td></tr>" for k,v in fact["specs"].items()) + "</table>"
        res._content = html.encode("utf8")
        return res


def gather(session, n=120, timeout=400):
    item = target()
    return collect(session, ranked(n), [item], missing_index([(item, 3, True)]), time.monotonic()+timeout)


def test_real_series_proof_and_independent_matching_never_create_a_rank():
    sample = next(r for r in reviewed_rows({}) if r["source_product_id"] == "2645800")
    assert sample["series_url"] == SERIES and "source_rank" not in sample
    payload = {"items": [target()], "sources":["ZOL"]}
    stats = attach_links(payload, {"period":"20261227", "sources":{PC:[sample]}})
    assert stats["by_source"][PC]["series_added"] == 1
    assert PC not in payload["items"][0].get("source_ranks", {})
    assert payload["items"][0]["listing_evidence"][PC]["series_proof"] == example()["series_proof"]
    for bad in (dict(sample, detail_title=FIRST), dict(sample, source_rank=1),
                dict(sample, series_url=ROOT+"/series/999.html"), dict(sample, price_url=sample["source_url"]),
                dict(sample, memory_gb=16), dict(sample, refresh_rate=None)):
        assert not attach_links({"items":[target()],"sources":["ZOL"]},
                                {"period":"20261227","sources":{PC:[bad]}})["added_links"]


def test_supplement_has_own_details_and_never_counts_toward_ranking_minimum():
    session = Source()
    rows = gather(session)
    assert len(session.requests) == 2 and len(rows) == 119
    assert len(series_members(rows)) == 1
    assert len(gather(Source(), 50)) == 50
    before = target()
    payload = {"items":[deepcopy(before)], "sources":["ZOL"]}
    report = attach_links(payload, {"kind":"gap","period":"20261227","sources":{PC:rows}})
    assert report["by_source"][PC]["ranking_rows"] == 119
    assert report["by_source"][PC]["series_details"] == 1 and report["added_links"] == {PC:1}
    assert payload["items"][0]["numeric_keypad"] is True and "price" not in payload["items"][0]
    assert not series_members(gather(Source(changed_title=True)))
    assert not series_members(gather(Source(backlink=ROOT+"/series/9.html")))
    assert not series_members(gather(Source(status=403)))
    busy = Source()
    assert gather(busy, timeout=1) == ranked() and not busy.requests


def test_sealed_series_batch_rejects_duplicate_or_stale_detail_and_non_gap():
    rows = gather(Source())
    member = series_members(rows)[0]
    member["fetched_at"] = NOW
    def load(records, gap=True):
        data = dict(started="2026-12-27T00:30:00Z", period="20261227", schema=1, commit="a"*40,
                    kind="gap", baseline_sha256="b"*64, sources={PC:records}, failed={"ZOL":"x", "JD":"x"})
        if not gap:
            data.update(kind="increment",period="20261216")
        raw = json.dumps(data).encode()
        return check_batch(raw,digest(raw),data["period"],data["commit"])
    assert load(rows)["sources"][PC] == rows
    with pytest.raises(ValueError):
        load(rows, False)
    with pytest.raises(ValueError):
        load(rows[:49])
    with pytest.raises(ValueError):
        load(rows+[ranked()[-1]])
    duplicate = deepcopy(rows)
    duplicate[0]["pc_siblings"].append(member)
    with pytest.raises(ValueError):
        load(duplicate)
    for invalid_time in ("2026-12-26T00:30:00Z", "2026-12-27T06:03:00Z", ""):
        stale = deepcopy(rows)
        stale[0]["fetched_at"] = invalid_time
        with pytest.raises(ValueError):
            load(stale)
    member["fetched_at"] = "2026-12-26T00:30:00Z"
    with pytest.raises(ValueError):
        load(rows)


def test_gap_worker_follows_only_real_parent_links_through_one_pacer(monkeypatch):
    from scripts import aws_collect as worker

    cards = ranked(50)
    for card in cards:
        for key in ("series_url", "spec_url", "gap_target", "fetched_at"):
            card.pop(key)
    parent = cards[0]
    baseline = dict(target(), source_urls={PC:parent["source_url"]}, atomic_source_names=[PC],
                    title=FIRST, memory_gb=16)
    monkeypatch.setattr(worker, "gap_pages", lambda *args: [1])
    monkeypatch.setattr(worker, "ranking", lambda *args: deepcopy(cards))
    monkeypatch.setattr(worker, "check_live", lambda: 2)
    mock = Source()
    pacer = worker.RequestPacer()
    stop = time.monotonic()+300
    starts = []
    monkeypatch.setattr(pacer, "wait", lambda end: starts.append(end) or True)

    def send(adapter, request, **kwargs):
        assert kwargs["proxies"]["https"] == worker.PROXY
        if request.url == f"{ROOT}/asus/1_detail.html":
            res = requests.Response()
            res.url, res.status_code = request.url, 200
            html = f'<a class="fc-gray" href="{SERIES}">查看全部型号</a>'
            html += '<table><tr><th>内存容量</th><td>16GB</td></tr></table>'
            res._content = html.encode("gb18030")
        else:
            assert adapter.max_retries.total == 0
            res = mock.get(request.url, allow_redirects=False, timeout=kwargs["timeout"])
        res.request = request
        return res

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    data = worker.collect(PC, [], stop, {"published":[baseline, target()]}, "20261228", pacer)
    assert starts == [stop]*3 and len(mock.requests) == 2
    assert len(data) == 50 and data[0]["series_url"] == SERIES
    child, = series_members(data)
    assert child["source_product_id"] == "2645800" and "source_rank" not in child
    assert child["memory_gb"] == 32 and data[0]["memory_gb"] == 16
