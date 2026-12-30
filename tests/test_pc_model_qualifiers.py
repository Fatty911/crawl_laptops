from copy import deepcopy

from scripts.gap_evidence import attach_links
from scripts.pc_reviewed import observations
from scripts.recover_pc_evidence import reviewed_rows


def match(rows, row):
    result = attach_links({"items": rows, "sources":["ZOL"]},
                          {"period":"20261227", "sources":{"PConline":[row]}})
    return result["added_links"]


def test_edition_year_order_and_literal_screen_position_do_not_permit_other_variants():
    cards = {url: fact["title"] for url, fact in observations().items()}
    probes = {row["source_product_id"]: row for row in reviewed_rows(cards)}
    for key, title, mismatch in [
        ("2608919", "联想拯救者Y9000P 2025至尊版", "联想拯救者Y9000P 2025"),
        ("2261339", "宏碁 传奇Go AI 16英寸", "宏碁 传奇Go AI 16"),
    ]:
        row = probes[key]
        spec = row["title"][row["title"].index("("):]
        item = {k:row[k] for k in ("brand","cpu","memory_gb","storage_gb","dedicated_gpu","screen_size",
                                   "resolution","refresh_rate","gpu")}
        item.update(source="ZOL", atomic_source_names=["ZOL"], source_count=1, title=title + spec,
                    source_urls={"ZOL":"https://detail.zol.com.cn/notebook/index1.shtml"})
        claimed = deepcopy(item)
        assert match([claimed], row) == {"PConline":1}
        assert claimed["listing_evidence"]["PConline"]["title"] == row["title"]
        assert not claimed.get("source_ranks")
        for bad in (dict(item, title=mismatch + spec), dict(item, refresh_rate=165),
                    dict(item, screen_size=14), dict(item, storage_gb=512),
                    dict(item, resolution="1920×1080")):
            assert match([bad], row) == {}
        for field in ("pc_model", "pc_year", "memory_gb", "cpu"):
            candidate = deepcopy(row)
            candidate["evidence"].pop(field)
            assert match([deepcopy(item)], candidate) == {}
        assert match([deepcopy(item),deepcopy(item)], row) == {}
        original = dict(item, title=row["title"])
        assert match([deepcopy(item),original], row) == {}


def pair(double_on_pc=True):
    hardware = dict(brand="微星", cpu="Ultra 7 255HX", gpu="NVIDIA GeForce RTX 5070 Ti",
                    memory_gb=16, storage_gb=1024, refresh_rate=240, screen_size=16,
                    resolution="2560×1600", dedicated_gpu=True)
    title = "星环16 AI 2025(Ultra7 255HX/16GB/1TB/RTX5070Ti)"
    pc_title = title[:-1] + "/2.5K/240Hz)"
    native = "https://product.pconline.com.cn/notebook/msi/98765.html"
    zol = "https://detail.zol.com.cn/notebook/index12345.shtml"
    evidence = dict(cpu="Intel Core Ultra 7 255HX", gpu="独立显卡 NVIDIA RTX 5070 Ti")
    pc = dict(hardware, source="PConline", source_url=native, atomic_source_names=["PConline"],
              title=("MSI 微星" if double_on_pc else "微星") + pc_title,
              gap_target=True, source_product_id="98765", spec_url=native[:-5]+"_detail.html",
              fetched_at="2026-12-29T02:30:00Z", price=9000, price_checked_at="2026-12-29T02:29:57Z",
              evidence=dict(evidence, pc_model=pc_title, pc_year="2025年", memory_gb="16GB", storage_gb="1TB"))
    item = dict(hardware, source="ZOL", source_url=zol, source_urls={"ZOL":zol},
                title=("微星" if double_on_pc else "msi微星") + title,
                evidence=evidence, atomic_source_names=["ZOL"], numeric_keypad=True, keyboard_backlight=True)
    return item, pc


def test_parallel_brand_requires_independent_complete_and_unique_details():
    for direction in (True, False):
        item, pc = pair(direction)
        claimed = deepcopy(item)
        assert match([claimed], pc) == {"PConline":1}
        assert claimed["title"] == item["title"] and claimed["source_url"] == item["source_url"]
        assert claimed["listing_evidence"]["PConline"]["title"] == pc["title"]
        for patch in (dict(screen_size=None), dict(memory_gb=32), dict(storage_gb=512),
                      dict(refresh_rate=165), dict(resolution="2560×1440"), dict(dedicated_gpu=None),
                      dict(brand="华硕"), dict(title=item["title"].replace("AI", "AI Plus")),
                      dict(title=item["title"].replace("2025", "2024")),
                      dict(title=item["title"][:-1]+"/限定版)"), dict(gpu="RTX 5070"), dict(evidence={})):
            assert not match([dict(deepcopy(item), **patch)], pc)
        for patch in (dict(cpu="Ultra 7 255H"),dict(gpu="RTX 5070"),dict(pc_model="2025"),
                      dict(memory_gb="16GB/32GB"),dict(pc_year="2024年"),dict(storage_gb=None)):
            assert not match([deepcopy(item)],dict(pc, evidence=dict(pc["evidence"], **patch)))
        other = dict(item, title=pc["title"], source_url=item["source_url"].replace("12345", "23456"))
        assert not match([deepcopy(item),other],pc)
        assert not match([deepcopy(item),deepcopy(item)], pc)


def test_bilingual_replay_is_additive_and_preserves_receipt_and_dates():
    from scripts.process_aws_batch import replay_brand_pairs
    item, pc = pair()
    payload = dict(items=[item], sources=["ZOL"], aws={"sha256":"a"*64}, pipeline={"previous_gap":{"period":"20261229"}})
    batch = dict(kind="gap", period="20261229", sources={"PConline":[pc]})
    replay_brand_pairs(payload,batch)
    assert payload["pipeline"]["previous_gap"] == {"period":"20261229"}
    assert payload["pipeline"]["pc_brand_replay"]["added"] == 1
    assert item["source_urls"]["PConline"] == pc["source_url"]
    assert item["price_checked_at"] == pc["price_checked_at"]
    saved = deepcopy(payload)
    replay_brand_pairs(payload,batch)
    assert payload == saved
    another = dict(pc, source_url=pc["source_url"].replace("98765","99887"),
                   spec_url=pc["spec_url"].replace("98765","99887"), source_product_id="99887")
    target,_ = pair()
    assert not attach_links(dict(items=[target],sources=["ZOL"]),
                            dict(period="20261229",sources={"PConline":[pc,another]}))["added_links"]
