"""Exercise the actual collector, gap matching and daytime scheduler without network requests."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import aws_batch as batch, aws_collect as collect, aws_pipeline as pipeline
from scripts.gap_evidence import attach_links


def listing(n, *, name="战记", source="ZOL"):
    url = f"https://detail.zol.com.cn/notebook/index{n}.shtml"
    detail = f"https://detail.zol.com.cn/1/{n}/param.shtml"
    if source == "PConline":
        url = f"https://product.pconline.com.cn/notebook/hp/{n}.html"
        detail = url[:-5] + "_detail.html"
    return dict(source=source, atomic_source_names=[source], source_url=url, spec_url=detail,
                title=f"惠普{name}(i7-14650HX/32GB/1TB)", brand="惠普", source_product_id=str(n),
                cpu="i7-14650HX", memory_gb=32, storage_gb=1024, gpu="Intel UHD", dedicated_gpu=False,
                resolution="2560×1600", screen_size=16, refresh_rate=165, source_rank=n,
                fetched_at="2026-12-27T00:50:00+00:00", gap_target=True, evidence={"cpu": "i7-14650HX"})


def published(n, **kwargs):
    row = listing(n, **kwargs)
    row.pop("gap_target")
    return dict(row, source_count=1, source_urls={row["source"]: row["source_url"]},
                numeric_keypad=True, keyboard_backlight=True, price=4500,
                price_checked_at="2026-08-10T00:30:00+00:00")


def test_bounded_days_accept_frozen_history_and_reject_outside_window():
    timer = (Path(__file__).resolve().parents[1] / "deploy/crawl-laptops-gap.timer").read_text()
    assert "2026-12-27..29 08:25:00 Asia/Shanghai" in timer
    assert "2027/1-*-02..04,17..19 08:25:00 Asia/Shanghai" in timer
    for day in [*batch.GAP_DAYS, *batch.BRIDGE_DAYS, "20270102", "20270104", "20270217", "20280119"]:
        assert batch.gap_slot(day) is not None
    for day in ("20261221", "20261226", "20261230", "20270101", "20270105",
                "20270116", "20270120", "20271302", "2026122"):
        assert batch.gap_slot(day) is None
    data = dict(schema=1, kind="gap", started="2027-01-02T08:25:00+08:00", period="20270102",
                baseline_sha256="b" * 64, commit="a" * 40, sources={"ZOL": [listing(n) for n in range(1, 51)]},
                failed={"PConline": "incomplete", "JD": "incomplete"})
    raw = json.dumps(data).encode()
    assert batch.check_batch(raw, batch.digest(raw), "20270102", data["commit"]) == data
    data["sources"]["ZOL"].pop()
    raw = json.dumps(data).encode()
    with pytest.raises(ValueError, match="incomplete"):
        batch.check_batch(raw, batch.digest(raw), "20270102", data["commit"])


def test_new_gap_cannot_overtake_increment_or_repeat(tmp_path, monkeypatch):
    now = datetime.fromisoformat("2027-01-02T08:30:00+08:00")
    commit = "c" * 40
    assert pipeline.scheduled_tick(tmp_path, now, commit) == "waiting for increment"
    batch.atomic(tmp_path / "state.json", {"phase": "accepted", "period": "20270101"})
    folder = tmp_path / "gaps/20270102"
    folder.mkdir(parents=True)
    batch.atomic(folder / "state.json", {"phase": "no_candidates", "period": "20270102"})
    monkeypatch.setattr(pipeline, "collect", lambda *a, **kw: pytest.fail("repeated gap"))
    assert pipeline.scheduled_tick(tmp_path, now, commit) == "no_candidates"


def test_prioritise_dispute_then_visible_single_then_missing_fields_and_protect_native_head():
    first = dict(published(93, name="高"), conflicts={"dedicated_gpu": "待核"})
    second = published(95, name="中")
    third = dict(published(94, name="低"), atomic_source_names=["JD", "ZOL"], source_count=2)
    other = dict(published(91, name="其他"), dedicated_gpu=True)
    peers = {"published": [other, third, second, first]}
    cards = {i: listing(i, name=str(i)) for i in range(1, 141)}
    choices = collect.choose_ranked("ZOL", cards, peers, gap=True)
    assert [row["source_rank"] for row in choices if row["gap_target"]] == [93, 95, 94, 91]
    assert len(choices) == batch.MAX_ROWS
    regular = collect.choose_ranked("ZOL", cards, peers)
    assert {r["source_rank"] for r in regular} >= set(range(1, 91))
    assert [r["source_rank"] for r in regular if r.get("detail_priority") == 0] == [93]
    # A private unresolved configuration may prompt a full admission recheck on
    # increments but must never create a product in a link-only gap batch.
    old = {"ZOL": [listing(37)]}
    assert [r["source_rank"] for r in collect.choose_ranked("ZOL", cards, old) if r.get("refresh_detail")] == [37]
    assert not any(r["gap_target"] for r in collect.choose_ranked("ZOL", cards, old, gap=True))


def test_gap_spends_existing_page_budget_on_old_missing_prices():
    pages = collect.gap_pages("ZOL", "20270103", {"published": [published(2169)]})
    assert pages[:2] == [1, 46]
    assert len(pages) == len(set(pages)) == collect.SOURCES["ZOL"][1] + 1
    peers = {"published": [published(i * 48) for i in range(70, 76)]}
    focused = {p for day in batch.BRIDGE_DAYS for p in collect.gap_pages("ZOL", day, peers)}
    assert set(range(70, 76)) <= focused


def test_legacy_display_values_are_ranked_like_page_filters():
    rows = [dict(published(1), storage_gb="1024", memory_gb="24", brightness=b)
            for b in ("350 nit", "349 尼特", "未知", None)]
    assert [level for _, level, _ in collect.target_priorities({"published": rows})] == [1, 3, 1, 1]


def test_each_source_deadline_is_below_shared_cap(tmp_path, monkeypatch):
    calls = {}
    monkeypatch.setattr(collect, "check_isolation", lambda: None)
    monkeypatch.setattr(collect, "check_strategy", lambda: None)
    monkeypatch.setattr(collect, "check_live", lambda: 2)
    monkeypatch.setattr(collect.time, "monotonic", lambda: 10.0)

    def capture(source, prior, stop, peers, day, pacer):
        calls[source] = (stop, pacer)
        raise ValueError("incomplete")

    monkeypatch.setattr(collect, "collect", capture)
    collect.worker(tmp_path, tmp_path / "missing")
    assert {k: t - 10 for k, (t, _) in calls.items()} == collect.SOURCE_SECONDS
    assert len({p for _, p in calls.values()}) == 1
    assert max(collect.SOURCE_SECONDS.values()) < collect.COLLECTION_SECONDS
    with collect.session_for("https://www.jd.com/", calls["JD"][1], 11.0) as session:
        retry = session.get_adapter("https://www.jd.com/").max_retries.new()
        with pytest.raises(collect.requests.Timeout):
            retry.sleep(SimpleNamespace(headers={"Retry-After": "600"}))


def test_freshness_and_cache_failure_classification():
    now = datetime.now(timezone.utc)
    card = {k: v for k, v in listing(1).items() if k in ("title", "source_url", "source", "source_product_id")}
    old = dict(card, fetched_at=(now - timedelta(days=10)).isoformat(), evidence={"cpu": "i7-14650HX"},
               price=3999, price_url=card["source_url"], price_checked_at=(now - timedelta(days=30)).isoformat())
    assert not collect.recent_quote(old, now)
    assert collect.reuse(card, old, now) is None
    recent = dict(old, price_checked_at=(now - timedelta(days=29)).isoformat())
    assert collect.recent_quote(recent, now) and collect.reuse(card, recent, now)
    assert collect.reuse(dict(card, refresh_detail=True), recent, now) is None
    for warning in ("detail_failed:Timeout", "detail_failed:http_503", "detail_delisted",
                    "detail_failed:http_403", "detail_specs_unavailable", "detail_risk_verification"):
        module = SimpleNamespace(enrich_item=lambda _, row, delay: dict(row, crawl_warning=warning, cpu="wrong"))
        result = collect.observe(module, None, card, old)
        if warning in ("detail_failed:Timeout", "detail_failed:http_503"):
            assert result["cache_fallback"] == warning and result["fetched_at"] == old["fetched_at"]
            assert not any(k in result for k in ("cpu", "price", "price_checked_at", "price_url"))
        else:
            assert result["crawl_warning"] == warning and "cache_fallback" not in result
        assert "cache_fallback" not in collect.observe(module, None, dict(card, title="renamed"), old)
        expired = dict(old, fetched_at=(now - timedelta(days=31)).isoformat())
        assert "cache_fallback" not in collect.observe(module, None, card, expired)


def test_add_evidence_on_new_link_and_refresh_native_without_inflating_coverage():
    item = published(12)
    payload = {"items": [item], "sources": ["ZOL"]}
    row = dict(listing(12), brightness=400, price=5100, price_checked_at="2026-12-27T00:48:00+00:00")
    stat = attach_links(payload, {"period": "20261227", "sources": {"ZOL": [row]}})
    assert stat["multi_before"] == stat["multi_after"] == 0
    assert stat["added_links"] == {} and stat["newer_quotes"] == stat["refreshed"] == {"ZOL": 1}
    assert item["brightness"] == 400 and item["price"] == 5100
    pc = dict(listing(23, source="PConline"), storage_slots=2)
    data = {"period": "20261227", "sources": {"PConline": [pc]}}
    added = attach_links(payload, data)
    assert added["added_links"] == {"PConline": 1} and added["multi_after"] == 1
    assert item["storage_slots"] == 2 and item["numeric_keypad"] and item["keyboard_backlight"]
    again = attach_links(payload, data)
    assert again["refreshed"] == again["added_links"] == {}


@pytest.mark.parametrize("patch", [
    {"source_product_id": "15"}, {"source": "JD"}, {"resolution": "1920×1200"},
    {"refresh_rate": 240}, {"cpu": "i9-14900HX"}, {"title": listing(12)["title"] + " 新款"},
    {"gpu_conflict": True}, {"keyboard_backlight": False}, {"cache_fallback": "detail_failed:Timeout"},
    {"spec_url": "https://detail.zol.com.cn/2/12/param.shtml"}, {"dedicated_gpu_state": "optional"},
    {"price": 9999, "price_url": listing(24)["source_url"], "price_checked_at": "2026-12-27T01:00:00Z"},
])
def test_no_same_source_evidence_on_changed_or_unverified_listing(patch):
    item = published(12)
    before = deepcopy(item)
    row = {**listing(12), "brightness": 500, **patch}
    payload = {"items": [item], "sources": ["ZOL"]}
    assert attach_links(payload, {"period": "20261227", "sources": {"ZOL": [row]}})["refreshed"] == {}
    assert item == before
