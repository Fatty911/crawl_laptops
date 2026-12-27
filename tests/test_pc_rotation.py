"""Scheduling regression: urgent old pages must never evict the ordinary ranking window."""
from scripts import aws_collect as jobs, aws_batch as batch, pc_focus
import pytest

DAYS = ("20261228", "20261229", "20270102", "20270103", "20270104", "20270117", "20270118")


def listing(key, title="雷神猎刃 16 2024(i7-13620H/32GB/1TB/165Hz)"):
    return dict(source="PConline", title=title, brand="雷神", source_rank=key,
                source_product_id=str(key), atomic_source_names=["PConline"],
                source_url=f"https://product.pconline.com.cn/notebook/thunderobot/{key}.html")


def missing():
    return dict(source="ZOL", brand="雷神", title="雷神猎刃16 2024(i7-13620H/32GB/1TB)",
                atomic_source_names=["ZOL"], source_urls={"ZOL":"https://detail.zol.com.cn/notebook/index888.shtml"},
                cpu="i7-13620H", screen_size=16, refresh_rate=165, memory_gb=32, storage_gb=1024,
                dedicated_gpu=False)


def stale(page):
    r = missing()
    rank = (page - 1)*25+1
    return dict(r, atomic_source_names=["ZOL", "PConline"], source_ranks={"PConline": rank},
                source_urls={**r["source_urls"], "PConline":listing(rank)["source_url"]})


def test_every_normal_page_survives_seven_slots_including_a_month_wrap():
    peers = {"published": [missing(), *(stale(page) for page in range(2, 86, 3))],
             "pc_history": [dict(listing(n), crawl_warning="ranking_only") for n in range(40, 2900, 31)]}
    regular = set()
    deep = set()
    for day in DAYS:
        result = jobs.gap_pages("PConline", day, peers)
        start = 2 + batch.gap_slot(day) % 7 * 12
        assert result[:13] == [1, *range(start, start + 12)]
        assert len(result) == len(set(result)) == 25
        regular.update(result[1:13])
        deep.update(result[-4:])
    assert regular == set(range(2, 86)) and len(deep) == 28


@pytest.mark.parametrize("title", [
    "雷神猎刃16 2024(i7-13620H/32GB/1TB/240Hz)",
    "雷神猎刃16 2024(i7-12650H/32GB/1TB/165Hz)",
    "雷神猎刃16 2024(i5-1335U/32GB/1TB/165Hz)",
    "雷神猎刃16 2024(i7-1360P/32GB/1TB/165Hz)",
    "雷神猎刃16 2024(锐龙7 7840U/32GB/1TB/165Hz)",
    "雷神猎刃16 2024(酷睿Ultra X7 358H/32GB/1TB/165Hz)",
    "雷神猎刃16 2026(i7-13620H/32GB/1TB/165Hz)",
    "雷神猎刃16 2024(骁龙X Elite/32GB/1TB)",
    "雷神猎刃16 2024(i7-13620H/32GB/1TB/RTX4060)",
])
def test_conflicting_titles_are_not_restored_by_another_lookup(title):
    item = listing(400, title)
    assert not jobs.choose_ranked("PConline", {400:item}, {"published":[missing()]}, gap=True)[0]["gap_target"]


def test_unlinked_retry_and_existing_refresh_do_not_compete_for_the_same_slot():
    known = listing(2020)
    old = [dict(known, crawl_warning="ranking_only"), dict(listing(2110), crawl_warning="detail_failed:ProxyError")]
    focus = pc_focus.missing_index([(missing(),1,True)])
    result = pc_focus.followup_pages([1,2], old, focus, 0, linked={known["source_url"]})
    assert 81 not in result and 85 in result
    result = pc_focus.followup_pages([1,2], old, focus, 0, refresh=[(2,81),(3,81),(2,85),(2,87)])
    assert result.count(81) == result.count(85) == result.count(87) == 1


def test_covered_listing_without_history_is_not_an_unseen_filler():
    from datetime import datetime, timezone
    current = dict(stale(2), gpu="AMD Radeon 780M", price=6000, brightness=500,
                   price_checked_at=datetime.now(timezone.utc).isoformat())
    cards = {n:listing(n, f"雷神其它 {n}") for n in range(26, 150)}
    chosen = jobs.choose_ranked("PConline", cards, {"published":[current]}, gap=True)
    assert len(chosen) == 120 and not any(c["source_rank"] == 26 for c in chosen)


def test_new_observations_before_old_filler_do_not_replace_live_targets():
    cards = {n:listing(n, f"雷神其他型号{n}") for n in range(1, 165)}
    cards[164] = listing(164)
    peers = {"published":[missing()], "pc_history":[cards[k] for k in range(1, 29)]}
    chosen = jobs.choose_ranked("PConline", cards, peers, gap=True)
    assert chosen[0]["source_rank"] == 164 and chosen[0]["gap_target"]
    assert len(chosen) == 120 and not any(r["source_rank"] <= 28 for r in chosen)
    assert sum(r["gap_target"] for r in chosen) == 1
