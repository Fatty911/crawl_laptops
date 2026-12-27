"""Offline gap accounting and strict repair of pre-ledger secondary links."""
from copy import deepcopy
import json

import pytest

from scripts.gap_evidence import attach_links

PC = "PConline"
NOW = "2026-12-27T00:35:00+00:00"
NEXT = "2026-12-28T00:35:00+00:00"


def listing(key="17"):
    url = f"https://product.pconline.com.cn/notebook/asus/{key}.html"
    return dict(title="华硕测试16 Pro 2025(酷睿i7-14650HX/16GB/1TB/RTX5060/165Hz)", brand="华硕",
                source=PC, source_product_id=key, source_url=url, spec_url=url[:-5] + "_detail.html",
                atomic_source_names=[PC], source_rank=10, gap_target=True, fetched_at=NOW,
                cpu="i7-14650HX", gpu="NVIDIA GeForce RTX5060", dedicated_gpu=True,
                memory_gb=16, storage_gb=1024, screen_size=16, resolution="2560x1600", refresh_rate=165,
                brightness=500, price=8999, price_url=url, price_checked_at=NOW,
                evidence={"cpu": "i7-14650HX", "gpu": "显卡芯片: NVIDIA GeForce RTX5060"})


def published(linked=True):
    url = "https://detail.zol.com.cn/notebook/index123.shtml"
    urls = {"ZOL": url}
    if linked:
        urls[PC] = listing()["source_url"]
    item = dict(listing(), title="华硕测试16 Pro 2025(i7 14650HX/16GB/1TB/RTX5060)", cpu="i7 14650HX",
                source_urls=urls, source_product_id="123", source_url=url, source="+".join(urls),
                spec_url="https://detail.zol.com.cn/1/123/param.shtml", atomic_source_names=list(urls),
                source_count=len(urls), gpu="RTX 5060", numeric_keypad=True, keyboard_backlight=True,
                resolution="2560×1600", price=7200, price_url=url, price_checked_at="2026-12-15T03:00:00Z")
    for field in ("gap_target", "brightness"):
        del item[field]
    return item


def replay(item, rows, other=None, more=()):
    batch = {"period": "20261227", "sources": {PC: rows, **(other or {})}}
    payload = {"items": [item, *more], "sources": list(item["atomic_source_names"])}
    result = attach_links(payload, batch)
    assert json.loads(json.dumps(result)) == result
    for counters in result["by_source"].values():
        assert counters["detail_targets"] == counters["detail_success"] + sum(counters["failures"].values())
        assert counters["rows"] == sum(counters[k] for k in ("added", "refreshed", "rebuilt")) + sum(
            counters["discarded"].values()) + sum(counters["failures"].values())
    return result


def test_rebuild_recovers_parameters_never_price_or_admission():
    item, row = published(), listing()
    before = deepcopy(item)
    result = replay(item, [row])
    assert result["rebuilt"] == {PC: 1} and not result["newer_quotes"] and not result["added_links"]
    assert result["multi_before"] == result["multi_after"] == 1
    assert item["listing_evidence"][PC]["title"] == row["title"]
    assert item["listing_evidence"][PC]["source_product_id"] == row["source_product_id"]
    assert item["field_evidence"]["brightness"][0]["source"] == PC and item["brightness"] == 500
    assert not item.get("offers")
    for field in ("source_urls", "atomic_source_names", "numeric_keypad", "keyboard_backlight",
                  "cpu", "price", "price_url", "price_checked_at"):
        assert item[field] == before[field]
    snapshot = deepcopy(item)
    assert not replay(item, [row])["newer_quotes"] and item == snapshot
    assert not replay(item, [dict(row, fetched_at=NEXT)])["newer_quotes"]
    fresh = dict(row, fetched_at=NEXT, price_checked_at=NEXT)
    assert replay(item, [fresh])["newer_quotes"] == {PC: 1}


@pytest.mark.parametrize("patch", [
    {"title": "华硕测试16 Pro 2025"}, {"source_product_id": "171"}, {"spec_url": listing("18")["spec_url"]},
    {"spec_url": listing()["spec_url"] + "?other=12"}, {"cache_fallback": "detail_failed:Timeout"},
    {"gap_target": False}, {"crawl_warning": "detail_risk_verification"}, {"crawl_warning": "ranking_only"},
    {"evidence": {}}, {"evidence": {"gpu": listing()["title"]}},
    {"evidence": {"cpu": "i9-14900HX", "gpu": "RTX 5060"}}, {"gpu": "RTX 5070"},
    {"memory_gb": 32}, {"storage_gb": 512}, {"resolution": ""}, {"refresh_rate": None},
    {"screen_size": None}, {"screen_size": 14}, {"refresh_rate": 240}, {"resolution": "1920×1200"},
    {"keyboard_backlight": False}, {"numeric_keypad": False}, {"dedicated_gpu": False},
    {"title": listing()["title"].replace("1TB", "512GB")}, {"title": listing()["title"].replace("165", "240")},
    {"title": listing()["title"].replace("14650", "13650")}, {"title": listing()["title"].replace("2025", "2024")},
])
def test_no_rebuild_on_incomplete_or_inconsistent_secondary_facts(patch):
    item = published()
    result = replay(item, [dict(listing(), **patch)])
    assert item == published() and not result["rebuilt"] and not result["refreshed"]


def test_old_identity_conflicts_do_not_change_ownership_or_admission():
    for old in ({"title": "之前同一链接下的另一款"}, {"source_product_id": "18"}, {"url": listing("19")["source_url"]}):
        item = dict(published(), listing_evidence={PC: old})
        before = deepcopy(item)
        result = replay(item, [listing()])
        assert result["by_source"][PC]["discarded"] == {"unverified_listing": 1} and item == before
    item = dict(published(), source_url=listing()["source_url"])
    before = deepcopy(item)
    assert not replay(item, [listing()])["rebuilt"] and item == before
    item = published()
    mismatch = dict(listing(), gpu="RTX 5070", storage_gb=512)
    result = replay(item, [mismatch])
    assert result["by_source"][PC]["linked_mismatch"] == 1 and item == published()


def test_duplicate_provider_candidates_are_not_attached_and_distinct_providers_are_independent():
    item = published(False)
    result = replay(item, [listing(), listing("18")])
    assert item == published(False) and result["by_source"][PC]["discarded"] == {"competing_observations": 2}
    result = replay(item, [listing()], more=[deepcopy(item)])
    assert item == published(False) and result["by_source"][PC]["discarded"] == {"ambiguous_sku": 1}
    native = dict(item, gap_target=True, price=7999, price_checked_at=NOW, brightness=500)
    result = replay(item, [listing()], {"ZOL": [native]})
    assert result["added_links"] == {PC: 1} and result["refreshed"] == {"ZOL": 1}
    assert {f["source"] for f in item["field_evidence"]["cpu"]} == {PC, "ZOL"}
    assert item["multi_verified"] and item["source_count"] == 2


def test_failure_accounting_uses_safe_codes_and_excludes_ranking_only_rows():
    item = published(False)
    result = replay(item, [dict(listing("18"), gap_target=False, crawl_warning="ranking_only"),
                           dict(listing("19"), crawl_warning="detail_failed:ProxyError"),
                           dict(listing("20"), crawl_warning="private ad-hoc failure message"),
                           dict(listing("21"), cache_fallback=True),
                           dict(listing(), detail_retry="detail_failed:ProxyError")])
    report = result["by_source"][PC]
    assert (report["rows"], report["detail_targets"], report["detail_success"]) == (5, 4, 1)
    assert report["added"] == 1 and report["discarded"] == {"not_targeted": 1}
    assert report["failures"] == {"detail_failed:ProxyError": 1, "other_warning": 1, "cached_detail": 1}
    assert report["retried"] == report["recovered"] == 1
    assert "private" not in json.dumps(result)


def test_detail_url_without_hardware_page_and_duplicate_ids_are_not_proof():
    from scripts.crawl_pconline import title_fields
    row = listing()
    provisional = dict(row, **title_fields(row["title"]))
    item = published(False)
    result = replay(item, [provisional])
    assert result["by_source"][PC]["failures"] == {"invalid_native": 1}
    result = replay(item, [row, dict(row, source_rank=1)])
    assert result["by_source"][PC]["discarded"] == {"duplicate_native_id": 2}
    assert item == published(False)
