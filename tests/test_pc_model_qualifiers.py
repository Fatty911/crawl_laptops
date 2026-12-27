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
