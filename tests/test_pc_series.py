"""Offline all-models and per-SKU proof fixtures for PConline."""

from copy import deepcopy
import hashlib

from bs4 import BeautifulSoup
import pytest

from scripts.pc_series import series_cards, series_url, valid_proof


ORIGIN = "https://product.pconline.com.cn"
SERIES = ORIGIN + "/notebook/series/445796.html"
PRODUCT = ORIGIN + "/notebook/asus/2645800.html"
TITLE = "华硕 天选6 Pro 酷睿版(酷睿Ultra9 275HX/32GB/1TB/RTX5060/2.5K/165Hz)"
SHA = "0123456789abcdef" * 4


def page(markup):
    return BeautifulSoup(markup, "html.parser")


def link(url=PRODUCT, name=TITLE, kind="series-core-diff__prod-name"):
    return f'<a class="{kind}" href="{url}">{name}</a>'


def observation():
    card, = series_cards(page(link()), SERIES, SHA)
    return dict(card, spec_url=PRODUCT[:-5] + "_detail.html",
                detail_title=TITLE.replace(" ", ""), detail_sha256="b" * 64)


def test_only_one_distinct_all_models_link_is_usable():
    assert series_url(None) is None and series_cards(None, SERIES, SHA) == []
    assert not valid_proof(None)
    other = SERIES.replace("445796", "445616")
    nav = link(other, "查看全部型号", "cube-item") + link(other, "系列产品", "fc-gray")
    primary = link(SERIES, "共 14 款，查看全部型号&gt;&gt;", "fc-gray")
    duplicate = link("/notebook/series/445796.html", "查看 <span>全部</span> 型号", "fc-gray")
    assert series_url(page(nav)) is None
    assert series_url(page(duplicate)) == SERIES
    assert series_url(page("<nav>" + primary + "</nav>")) is None
    assert series_url(page(nav + primary + duplicate)) == SERIES
    assert series_url(page(primary + link(other, "查看全部型号", "fc-gray"))) is None


def test_select_only_model_links_and_never_create_a_rank_or_price():
    second = PRODUCT.replace("2645800", "2645819")
    other = TITLE.replace("32GB", "16GB")
    html = (
        link(PRODUCT, TITLE, "product-meta__title") + link(PRODUCT, TITLE.replace(" ", ""))
        + link(second.removeprefix("https:"), other)
        + link("/notebook/asus/777.html", "查看参数配置")
        + link("/notebook/asus/888.html", "下一页")
        + link("/notebook/asus/999.html", TITLE, "other-link")
        + '<div role="navigation">' + link("/notebook/asus/111.html") + "</div>"
        + link("/notebook/lenovo/321.html", "联想 ThinkBook 16")
        + link("/notebook/series/999.html") + "<b>¥3999 榜单 #2</b>"
    )
    first, sibling = series_cards(page(html), SERIES, SHA)
    assert first["source_url"] == PRODUCT and first["source_product_id"] == "2645800"
    assert sibling["source_url"] == second and sibling["source_product_id"] == "2645819"
    for row, title in ((first, TITLE), (sibling, other)):
        assert row["title"] == row["model"] == title
        assert row["source"] == "PConline" and row["atomic_source_names"] == ["PConline"]
        assert row["brand"] == "华硕" and row["gap_target"] is True
        assert row["series_proof"] == {"url": SERIES, "title": title, "sha256": SHA}
        assert not {"price", "price_url", "source_rank", "source_ranks", "spec_url"} & row.keys()
        assert not valid_proof(row)


def test_series_digest_binds_to_preserved_response_bytes_if_available():
    soup = page(link())
    raw = link().encode("gb18030")
    soup._raw_response_content = raw
    digest = hashlib.sha256(raw).hexdigest()
    assert series_cards(soup, SERIES, digest)[0]["series_proof"]["sha256"] == digest
    assert series_cards(soup, SERIES, SHA) == []


def test_duplicate_id_with_competing_names_or_directories_is_never_salvaged():
    for conflicting in (link(PRODUCT, TITLE.replace("32GB", "64GB")),
                        link(PRODUCT.replace("/asus/", "/lenovo/"))):
        for markup in (link() + conflicting, conflicting + link()):
            assert series_cards(page(markup + link()), SERIES, SHA) == []
    other = link(PRODUCT.replace("/asus/2645800", "/lenovo/123"))
    assert series_cards(page(link() + other), SERIES, SHA) == []


@pytest.mark.parametrize("url", [
    "http://product.pconline.com.cn/notebook/series/445796.html",
    SERIES + "?id=1", SERIES + "#", SERIES + "?", SERIES + "#tab",
    SERIES.replace("445796", "０１"), SERIES.replace("445796", "0"),
    SERIES.replace("445796", "1" * 21), SERIES.replace(".cn/", ".cn.evil.example/"),
    SERIES.replace("/series/", "/asus/"), SERIES.replace("/series/", "/x/../series/"),
    SERIES.replace("https://", "https://other@"), "//example.org/notebook/series/123.html",
])
def test_reject_invalid_series_destinations(url):
    assert series_url(page(link(url, "查看全部型号", "fc-gray"))) is None
    assert series_cards(page(link()), url, SHA) == []
    row = observation()
    row["series_proof"]["url"] = url
    assert not valid_proof(row)


@pytest.mark.parametrize("url", [
    PRODUCT + "?aff=1", PRODUCT + "#tab", PRODUCT + "#", PRODUCT.replace("https:", "http:"),
    PRODUCT.replace(".cn/", ".cn.example.org/"), PRODUCT.replace("2645800", "02645800"),
    PRODUCT.replace("/notebook/", "/phone/"), PRODUCT.replace("/asus/", "/../"),
    PRODUCT.replace("/asus/", "/series/"), PRODUCT.replace(".html", "_detail.html"),
    PRODUCT.replace(".html", "_price.html"), PRODUCT.replace("/asus/", "/asus%2f/"),
    PRODUCT.replace(".cn/", ".cn:443/"), PRODUCT.replace("https://", "https://other@"),
])
def test_reject_non_product_urls_in_both_directions(url):
    assert not series_cards(page(link(url)), SERIES, SHA)
    assert not valid_proof(dict(observation(), source_url=url, spec_url=url[:-5] + "_detail.html"))


@pytest.mark.parametrize("digest", [None, 123, {}, "g" * 64, "0" * 63, "f" * 65, SHA + "\n"])
def test_reject_bad_digests(digest):
    assert not series_cards(page(link()), SERIES, digest)
    row = observation()
    assert not valid_proof(dict(row, detail_sha256=digest))
    row["series_proof"]["sha256"] = digest
    assert not valid_proof(row)


def test_proof_compares_the_whole_native_title_and_ignores_only_layout():
    row = observation()
    original = deepcopy(row)
    assert valid_proof(row)
    assert valid_proof(dict(row, series_url=SERIES))
    assert not valid_proof(dict(row, series_url=SERIES.replace("445796", "445616")))
    assert valid_proof(dict(row, detail_title=TITLE.replace("(", "（").replace(")", "）").replace(" ", "\t")))
    for key in ("title", "model", "detail_title"):
        assert not valid_proof(dict(row, **{key: TITLE.replace("Pro", "Max")}))
    assert not valid_proof(dict(row, series_proof={**row["series_proof"], "title": TITLE.replace("1TB", "2TB")}))
    assert row == original


@pytest.mark.parametrize("patch", [
    {"source": "ZOL"}, {"atomic_source_names": ["PConline", "JD"]}, {"gap_target": False},
    {"source_product_id": "2645819"}, {"source_product_id": 2645800}, {"source_url": None},
    {"spec_url": PRODUCT}, {"spec_url": PRODUCT[:-5] + "_detail.html#top"},
    {"source_rank": 1}, {"source_rank": None}, {"source_ranks": {}}, {"source_urls": {}},
    {"cache_fallback": "detail_failed:Timeout"}, {"crawl_warning": "detail_delisted"},
    {"from_cache": True}, {"cached": True}, {"error": "failed"},
    {"series_proof": None}, {"series_proof": []}, {"detail_title": None}, {"detail_title": " "},
    {"title": []}, {"title": ""}, {"detail_title": TITLE + "参数_其他机型"},
])
def test_reject_unverified_or_ranked_rows(patch):
    assert not valid_proof(dict(observation(), **patch))
