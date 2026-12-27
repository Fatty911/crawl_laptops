"""Re-use page positions only, never an old card as a new observation."""
import json

from scripts import aws_batch as batch, aws_collect as collect, pc_focus as pc
from scripts import crawl_pconline as source

DAY = "20261227"
REV = "f" * 40


def card(n, **patch):
    row = dict(source="PConline", source_product_id=str(n), atomic_source_names=["PConline"],
               title="雷神T-Book 16D(酷睿i7-13620H/32GB/1TB)", brand="雷神",
               source_url=f"https://product.pconline.com.cn/notebook/thunderobot/{n}.html",
               source_rank=n, crawl_warning="detail_failed:ProxyError", price=5999)
    return {**row, **patch}


def target():
    return dict(title="雷神T-BOOK 16D 2024(i7 13620H/32GB/1TB)", source="ZOL", brand="雷神",
                source_urls={"ZOL": "https://detail.zol.com.cn/notebook/index21.shtml"},
                atomic_source_names=["ZOL"], dedicated_gpu=False, memory_gb=32,
                storage_gb=1024, screen_size=16, refresh_rate=120, cpu="i7-13620H")


def test_old_failure_can_schedule_only_a_new_page_and_live_card(tmp_path):
    root = tmp_path / "gaps"
    old = root / DAY
    old.mkdir(parents=True)
    saved = [card(n) for n in range(600, 650)]
    raw = dict(schema=1, commit=REV, period=DAY, kind="gap", baseline_sha256="e"*64,
               started="2026-12-27T00:34:00Z", sources={"PConline": saved},
               failed={"JD": "incomplete", "ZOL": "incomplete"})
    batch.atomic(old / batch.ASSET, raw)
    sha = batch.digest((old / batch.ASSET).read_bytes())
    batch.atomic(old / "receipt.json", dict(phase="accepted", period=DAY, origin=batch.lineage(raw, sha)))
    hints = pc.past_cards(root/"20261228", "20261228")
    assert len(hints) == 50 and all("price" not in r for r in hints)
    peers = {"published": [target()], "pc_history": hints}
    pages = collect.gap_pages("PConline", "20261228", peers)
    assert 25 in pages and 26 in pages and len(pages) == len(set(pages)) <= 25
    assert any(page > 85 for page in pages)
    assert collect.choose_ranked("PConline", {}, peers, gap=True) == []
    fresh = card(777, price=4599, crawl_warning=None)
    selected = collect.choose_ranked("PConline", {"777":fresh}, peers, gap=True)
    assert selected == [dict(fresh, gap_target=True)]
    assert "source_urls" not in selected[0]
    assert pc.past_cards(root/"20261227", DAY) == []
    assert pc.past_cards(root/"20270303", "20270303") == []
    (old / batch.ASSET).write_bytes(b"[]")
    assert pc.past_cards(root/"20261228", "20261228") == []


def test_no_price_or_identity_is_inferred_from_priority():
    focus = pc.missing_index([(target(), 1, True)])
    assert pc.hint_priority(card(12), focus) == 1
    for sub in ("i7-12650H/32GB/1TB", "i7-13620H/32GB/1TB/RTX4050",
                "i7-13620H/32GB/1TB/165Hz", "i7-13620H/32GB/512GB"):
        assert pc.hint_priority(card(9, title=f"雷神T-Book 16D({sub})"), focus) is None
    unrelated = card(13, title="雷神T-Book 16D Pro(酷睿i7-13620H/32GB/1TB)")
    assert pc.hint_priority(unrelated, focus) is None
    assert pc.followup_pages([1, 2], [card(1000, crawl_warning="detail_failed:http_403")],
                             focus, 0) == [1, 2, 86, 87, 88, 89]


def test_native_processor_and_memory_specs_override_the_title():
    row = card(777)
    row.update(source.title_fields(row["title"]))
    specs = {"处理器":"Intel Core i7-12650H", "内存容量":"16GB", "硬盘容量":"512GB SSD",
             "显卡类型":"核芯显卡", "上市时间":"2024年", "型号别称":"T-Book 16D"}
    result = source.apply_detail_specs(row, specs)
    assert result["cpu"] == "i7-12650H" and result["evidence"]["cpu"] == specs["处理器"]
    assert (result["memory_gb"], result["storage_gb"]) == (16, 512)
    assert result["evidence"]["pc_year"] == "2024年"
