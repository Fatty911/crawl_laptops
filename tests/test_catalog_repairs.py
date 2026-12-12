from bs4 import BeautifulSoup
import pytest

from scripts import aws_collect, crawl_pconline as pc, crawl_jd
from scripts.catalog_evidence import apply_listing_facts
from scripts.crawler_utils import clean_catalog_fields, normalize_resolution
from scripts.merge_data import merge_group

URL = "https://product.pconline.com.cn/notebook/hp/2900791.html"
TITLE = "惠普战66 2026 酷睿版(酷睿Ultra5 336H/16GB/1TB/2.5K/16英寸)"


def html(markup):
    return BeautifulSoup(markup, "html.parser")


def test_pconline_neighbouring_price_and_spec_help():
    listing = html(f"""
      <div class="item-wrap"><div class="item-detail">
        <div class="item-title"><a class="item-title-name" href="{URL}">{TITLE}</a></div>
      </div><div class="price price-now">￥12,199</div></div>
      <div class="item-wrap"><div class="item-title"><a href="/notebook/hp/9999.html">other</a></div>
        <span class="price-none">暂无经销商报价</span></div>""")
    rows = pc.parse_ranking_page(listing, 4)
    assert [(r["source_rank"], r["price"]) for r in rows] == [(76, 12199), (77, None)]
    detail = html("""<table><tr><th>分辨率</th><td>2560×1600
      <p>• <a>分辨率是什么</a><br>• <a>查看所有2560×1600惠普(HP)</a></p></td></tr></table>
      <a class="r-price" href="/notebook/hp/1111_price.html">￥999</a>
      <a class="r-price" href="/notebook/hp/2900791_price.html"><em>￥</em>12199</a>""")
    assert pc.parse_specs(detail)["分辨率"] == "2560×1600"
    target = URL.replace(".html", "_detail.html")
    assert pc.listing_price(detail, target, URL) == 12199
    assert pc.listing_price(detail, target, URL.replace("2900791", "1111")) is None
    assert pc.listing_price(html('<span class="panel_peers_price">￥11999</span>'), URL, URL) is None
    assert pc.listing_price(html('<div class="product-meta__priceBlock"><strong class="product-meta__priceStrong">￥12199</strong></div>'), URL, URL) == 12199


@pytest.mark.parametrize("text", ["已下市", "暂无报价", "¥0", "¥9999起", "满300减50", "￥10,000-12,000"])
def test_only_single_positive_offer(text):
    assert pc.quoted_price(html(f"<div>{text}</div>").div) is None


def test_normalization_keeps_secondary_modes_and_ports():
    assert normalize_resolution("3840x2400(1920*1200) 超高清屏") == "3840×2400 / 1920×1200"
    assert normalize_resolution("2.5K") == "2.5K"
    cleaned = clean_catalog_fields(dict(resolution="2560x1600 超高清屏",
        gpu="NVIDIA RTX 5060 点击型号查看完整天梯图",
        ports=["HDMI接口 • HDMI是什么 • 查看所有HDMI接口惠普(HP) , 耳机/麦克风插孔 , RJ45 • RJ45是什么 • 查看所有RJ45惠普(HP)"]))
    assert cleaned["resolution"] == "2560×1600"
    assert cleaned["gpu"] == "NVIDIA RTX 5060"
    assert cleaned["ports"] == ["HDMI接口, 耳机/麦克风插孔 , RJ45"]


def test_verified_quote_no_eligibility_or_title_inference():
    row = dict(title=TITLE, source_urls={"PConline": URL}, atomic_source_names=["PConline"], price=None)
    wrong = dict(row, title=TITLE.replace("16GB", "32GB"))
    apply_listing_facts({"items": [wrong], "sources": ["PConline"]})
    assert wrong["price"] is None
    apply_listing_facts({"items": [row], "sources": ["PConline"]})
    assert row["price"] == 12199 and "numeric_keypad" not in row
    row["price"] = 10999
    apply_listing_facts({"items": [row], "sources": ["PConline"]})
    assert row["price"] == 10999


def test_variant_conflict_and_ambiguous_link_are_rejected():
    title = "联想拯救者 R9000K 2022(R7 6800H/16GB/1TB/RX6700M)"
    item = dict(title=title, brand="联想", cpu="R7 6800H", memory_gb=16, storage_gb=1024,
                source="ZOL", atomic_source_names=["ZOL"], gpu="RX 6700M")
    for items in [[dict(item, gpu="RX 6850M XT")], [dict(item, memory_gb=32)], [item, item.copy()]]:
        apply_listing_facts({"items": items, "sources": ["ZOL"]})
        assert all(i["atomic_source_names"] == ["ZOL"] for i in items)
    apply_listing_facts({"items": [item], "sources": ["ZOL"]})
    assert item["source_count"] == 2 and item["source_urls"]["PConline"].endswith("1630767.html")
    assert not item.get("price")


def test_rank_order_and_peer_scheduling_do_not_create_links():
    rows = {n: dict(title=f"惠普机型{n}(Ultra5 336H/16GB/1TB)", source="PConline",
                    source_rank=n, brand="惠普") for n in range(1, 131)}
    peer = dict(rows[130], source="ZOL", atomic_source_names=["ZOL"], cpu="Ultra5 336H",
                memory_gb=16, storage_gb=1024)
    chosen = aws_collect.choose_ranked("PConline", rows, {"published": [peer]})
    assert [r["source_rank"] for r in chosen] == [*range(1, 120), 130]
    assert "source_urls" not in chosen[-1]
    assert aws_collect.NON_NOTEBOOK.search("电脑双肩包 16英寸")
    assert crawl_jd.title_spec_fields("笔记本 16G 内存")["storage_gb"] is None


def test_merge_preserves_price_provenance():
    first = dict(source="ZOL", source_url="zol", title=TITLE, price=None, spec_url="z", extra=1)
    second = dict(source="PConline", source_url=URL, title=TITLE, price=12199)
    result = merge_group([first, second])
    assert (result["price"], result["price_url"]) == (12199, URL)
