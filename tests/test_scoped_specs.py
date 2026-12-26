"""Deterministic detail-page evidence, including legacy product summaries."""
from types import SimpleNamespace

import pytest
import requests
from bs4 import BeautifulSoup

from scripts import crawl_jd as jd, crawl_machenike as mach, crawl_pconline as pc, crawl_zol as zol
from scripts.crawler_utils import (
    extract_brightness, gpu_fields, gpu_state, keyboard_flags, keyboard_states, make_session,
    specification_fields,
)


@pytest.mark.parametrize("description,pad,light", [
    ("数字小键盘和背光均为选配", "optional", "optional"),
    ("数字小键盘和键盘背光均不支持", "no", "no"),
    ("键盘背光与独立数字小键盘都需另购", "optional", "optional"),
    ("数字小键盘和背光均未标明", "unknown", "unknown"),
    ("键盘背光为无，支持数字小键盘", "yes", "no"),
    ("数字小键盘为选配；键盘背光为选配", "optional", "optional"),
    ("数字小键盘是可选项；键盘背光：为可选", "optional", "optional"),
    ("背光键盘：支持（选配）", "unknown", "optional"),
    ("键盘背光为无", "unknown", "no"),
    ("数字键区为否；键盘背光是未标明", "no", "unknown"),
    ("LED背光键盘", "unknown", "yes"),
    ("键盘采用LED背光", "unknown", "yes"),
    ("屏幕采用LED背光", "unknown", "unknown"),
    ("无LED背光键盘", "unknown", "no"),
    ("数字小键盘有吗", "unknown", "unknown"),
    ("背光键盘支持吗", "unknown", "unknown"),
    ("是否支持数字小键盘", "unknown", "unknown"),
    ("能否配备背光键盘", "unknown", "unknown"),
    ("有无数字小键盘", "unknown", "unknown"),
    ("是否支持数字小键盘: 是；有无背光：有", "yes", "yes"),
    ("有无数字小键盘: 否；能否配备背光键盘：不支持", "no", "no"),
    ("是否有背光键盘：选配", "unknown", "optional"),
    ("支持数字键盘吗？支持背光键盘吗？", "unknown", "unknown"),
    ("背光不可用", "unknown", "no"),
    ("背光不可选配", "unknown", "no"),
    ("backlight not available", "unknown", "no"),
    ("数字小键盘是否可用？键盘背光：看机型", "unknown", "unknown"),
    ("数字小键盘：待核，键盘背光：未确认", "unknown", "unknown"),
    ("全尺寸键盘，屏幕背光", "unknown", "unknown"),
    ("全尺寸背光键盘，无数字小键盘", "no", "yes"),
    ("不支持背光键盘，独立数字小键盘", "yes", "no"),
    ("无指纹识别，防泼溅背光数字键盘", "yes", "yes"),
    ("带数字小键盘的全尺寸暗影黑键盘，单区背光", "yes", "yes"),
    ("不带数字键盘及背光键盘", "no", "no"),
    ("数字键盘：未标明；键盘背光：无背光", "unknown", "no"),
    ("数字小键盘（选配）；键盘背光：可选", "optional", "optional"),
    ("无小键盘；有小键盘；键盘背光：-", "conflict", "unknown"),
    ("有数字键盘；不支持背光；背光键盘", "yes", "conflict"),
    ("number pad, individually adjustable RGB lighting", "yes", "yes"),
    ("without numeric keypad, Keyboard Light: yes", "no", "yes"),
    ("触控板虚拟数字键盘", "unknown", "unknown"),
])
def test_each_keyboard_claim_has_its_own_scope(description, pad, light):
    assert keyboard_states(description) == {"numeric_keypad": pad, "keyboard_backlight": light}
    flags = {"yes": True, "no": False}
    assert keyboard_flags(description) == (flags.get(pad), flags.get(light))


@pytest.mark.parametrize("text", ["不支持HDMI和USB4", "无DisplayPort接口与USB 4.0",
                                  "不支持 Thunderbolt 4 和 USB4", "不提供HDMI、DP和USB4",
                                  "HDMI和USB4均不支持", "USB4、HDMI及雷电4均为无"])
def test_port_qualification_follows_a_shared_list(text):
    result = specification_fields({"ports": [text]})
    assert result["usb4"] is False and result["thunderbolt_version"] is None
    assert specification_fields({"ports": ["不支持HDMI，支持USB4"]})["usb4"] is True


def test_official_table_keeps_unknown_optional_and_disputed_rows(monkeypatch):
    from scripts import crawl_keyboard_facts as facts
    monkeypatch.setattr(facts, "HP_LIST_URLS", ["index"])
    monkeypatch.setattr(facts.time, "sleep", lambda _: None)
    samples = ["数字小键盘和背光均为选配", "无数字小键盘，有数字小键盘", "未标明"]
    urls = [f"https://www.hpstore.cn/model-{n}.html" for n in range(3)]
    pages = {url: f'<title>惠普战66 16英寸</title><dd data-th="键盘">{text}</dd>'
             for url, text in zip(urls, samples)}
    pages["index"] = "".join(f'<a href="{url}">详情</a>' for url in urls)
    monkeypatch.setattr(facts, "fetch", pages.__getitem__)
    rows = facts.merge_duplicate_facts(facts.crawl_hp())
    assert [r["keyboard_states"]["numeric_keypad"] for r in rows] == ["optional", "conflict", "unknown"]
    assert all(r["numeric_keypad"] is None and r["keyboard_backlight"] is None for r in rows)
    assert [r["keyboard_text"] for r in rows] == samples


@pytest.mark.parametrize("model", ["独显+核显", "核芯+独立", "独立显卡+集成显卡", "核显+独显"])
def test_gpu_package_retains_outer_scope(model):
    text = f"双显卡({model})"
    assert gpu_state(text, "核芯显卡") == "yes"
    assert gpu_state("不支持" + text) == "no"
    assert gpu_state("选配" + text) == "optional"
    assert gpu_state(text + "为选配") == "optional"
    assert gpu_state(text + "不支持") == "no"
    assert gpu_state("是否支持" + text) == "unknown"


@pytest.mark.parametrize("text", ["HDMI 2.1 输入", "DP 1.4 输入", "DisplayPort 1.4 输入接口",
                                   "HDMI 2.1 input", "输入接口: HDMI2.1"])
def test_input_ports_are_not_video_outputs(text):
    assert specification_fields({"接口": text})["video_output"] is None
    assert specification_fields({"接口": text + "，HDMI2.1输出"})["video_output"] is True


def test_gpu_is_bound_to_the_configuration():
    assert gpu_state("RTX 5060", "集成显卡") == "conflict"
    for model in ("Intel UHD Graphics", "Intel HD Graphics", "AMD Radeon Graphics", "Intel(R) UHD Graphics"):
        assert gpu_state(model) == "no" and gpu_state("RTX 5060", model) == "conflict"
    assert gpu_state("无独立显卡", "AMD Radeon 780M") == "no"
    assert gpu_state("可选独显 RTX 4060") == "optional"
    assert gpu_state("独立显卡：可选 RTX 4060") == "optional"
    assert gpu_state("支持外接显卡，不支持独显直连") == "unknown"
    assert gpu_fields("双显卡(独立+核芯)", "核芯显卡") == ("dedicated", True)
    assert gpu_state("双显卡(独立+核芯)", "核芯显卡") == "yes"
    for text in ("双显卡(独显+核显)", "双显卡(核显+独显)", "双显卡(独显/集显)"):
        assert gpu_state(text, "Intel UHD Graphics") == "yes"
        assert gpu_fields(text, "Intel UHD Graphics") == ("dedicated", True)
    assert gpu_state("双显卡(独立+核芯)", "不支持独显") == "conflict"
    assert gpu_state("独显游戏本 RTX4060", "双显卡（独立+核芯）；Intel Arc 140V") == "yes"


@pytest.mark.parametrize("value,sdr,hdr", [
    ("HDR峰值: 1200 nits，SDR: 350 nits", 350, 1200),
    ("400cd/m²（典型） 1000尼特（HDR）", 400, 1000),
    ("1000尼特峰值，350尼特", 350, 1000),
    ("350尼特典型/1000尼特峰值", 350, 1000),
    ("1000nits (HDR) 350nits SDR", 350, 1000),
    ("1000尼特峰值 350尼特", 350, 1000),
    ("1000 nits HDR 350 nits", 350, 1000),
    ("1000尼特 峰值 350尼特", 350, 1000),
    ("SDR 350 nits HDR 1000 nits", 350, 1000),
    ("HDR 1000 nits SDR 350 nits", 350, 1000),
    ("500尼特，支持HDR", 500, None),
    ("HDR10，500尼特", 500, None),
    ("350 nits；支持 HDR10；500 nits 峰值", 350, 500),
    ("600nits 峰值", None, 600),
    ("HDR 500nit", None, 500),
    ("500nit / 600nit", None, None),
    ("350尼特", 350, None),
])
def test_brightness_modes_are_never_interchangeable(value, sdr, hdr):
    fields = specification_fields({"屏幕亮度": value})
    assert fields["brightness"] == extract_brightness(value) == sdr
    assert fields["hdr_brightness"] == hdr


@pytest.mark.parametrize("feature,field", [
    ("HDMI2.1", "video_output"), ("DP 1.4", "video_output"),
    ("USB4接口", "usb4"), ("USB 4.0 (40Gbps)", "usb4"), ("PD充电", "usb_pd"),
    ("USB4 40Gbps", "usb4"), ("PD 100W", "usb_pd"), ("PD 3.1 140W", "usb_pd"),
    ("USB4 40.0Gb/s接口", "usb4"), ("HDMI2.1 (48Gbps)", "video_output"),
])
def test_versioned_features_keep_negative_and_optional_qualifiers(feature, field):
    assert specification_fields({"接口": feature + "不支持"})[field] is False
    assert specification_fields({"接口": feature + "和USB4均不支持"})[field] is False
    assert specification_fields({"接口": feature + "和视频输出均不支持"})[field] is False
    assert specification_fields({"接口": feature + "和HDMI均为选配"})[field] is None


@pytest.mark.parametrize("text", ["不支持100W PD", "USB4和100W PD均不支持", "不支持1×100W PD和USB4",
                                  "PD 100W和1×HDMI均不支持", "无2个USB4和140W PD"])
def test_counts_and_power_preserve_negative_scope(text):
    ports = specification_fields({"接口": text})
    assert ports["usb_pd"] is False
    assert ports["usb4"] is not True and ports["video_output"] is not True


def test_chinese_port_names_arbitrary_labels_and_gpu_alternatives():
    for text in ("无2个外接显示器", "外接显示器×2不支持", "不支持2台外接显示器"):
        assert specification_fields({"接口": text})["video_output"] is False
    assert specification_fields({"接口": "选配2个外接显示器"})["video_output"] is None
    for value in ("按配置", "看机型", "部分机型支持", "因机型而异"):
        assert specification_fields({"USB4接口": value})["usb4"] is None
        assert gpu_state("独立显卡：" + value) in ("optional", "unknown")
    assert gpu_state("双显卡(核芯+独立)", "核显") == "yes"
    assert gpu_state("RTX4060/核显") == "conflict"
    assert gpu_state("核显/RTX4060") == "conflict"
    assert gpu_state("RTX4060+核显") == "yes"


@pytest.mark.parametrize("prefix", ["没有", "不支持", "不提供", "无法", "无", "不配备", "未配备", "不兼容", "可选", "选装"])
def test_connector_and_storage_qualifiers_apply_to_whole_specs(prefix):
    for connector in ("USB", "Type-C", "USB-C", "USB Type-C", "USB-C接口的"):
        for label in ("PD充电", "PD 100W", "100W PD", "Power Delivery"):
            assert specification_fields({"接口": prefix + connector + " " + label})["usb_pd"] is not True
        assert specification_fields({"接口": prefix + connector + " 视频输出"})["video_output"] is not True
    for count in ("2个M.2插槽", "双硬盘位", "M.2×2", "2 × M.2"):
        assert specification_fields({"存储接口": prefix + count})["storage_slots"] is None
    assert specification_fields({"硬盘接口": "2 × M.2"})["storage_slots"] == 2
    assert specification_fields({"存储接口": "2个M.2插槽"})["storage_slots"] == 2


@pytest.mark.parametrize("join", ["+", "、", "和", "与", "及", "/"])
def test_qualified_port_lists_cannot_assert_bandwidth_or_protocol(join):
    for text in (f"雷电4 40Gbps{join}USB4均为无", f"不支持雷电4 40Gbps{join}USB4"):
        result = specification_fields({"接口": text})
        assert result["thunderbolt_version"] is result["port_bandwidth_gbps"] is None
        assert result["usb4"] is False
    for text in (f"不支持USB4{join}HDMI", f"USB4{join}HDMI不支持"):
        result = specification_fields({"接口": text})
        assert result["video_output"] is result["usb4"] is False


def test_slot_counts_are_not_capacities_or_conflicting_counts():
    for label in ("M.2", "M.2接口", "硬盘位"):
        for size in ("2TB", "1 TB", "2.5TB", "4 GB", "512GB"):
            assert specification_fields({label: size})["storage_slots"] is None
    for slots in ("1个M.2，2个M.2", "M.2×2, 1个硬盘位", "双硬盘位；SSD插槽:1"):
        assert specification_fields({"硬盘描述": slots})["storage_slots"] is None
    assert specification_fields({"M.2接口": "2个"})["storage_slots"] == 2


def test_separate_brightness_labels_and_expansion_claims():
    row = specification_fields({"峰值亮度": "900尼特", "屏幕亮度": "350cd/m²",
                                "内存描述": "板载，不支持扩展", "硬盘扩展": "2个M.2插槽"})
    assert (row["brightness"], row["hdr_brightness"]) == (350, 900)
    assert row["memory_expandable"] is False and row["storage_slots"] == 2
    assert specification_fields({"内存扩展": "支持"})["memory_expandable"] is True
    unknown = specification_fields({"固态硬盘": "1TB PCIe 4.0 M.2 NVMe", "内存容量": "16GB"})
    assert unknown["storage_slots"] is unknown["memory_expandable"] is None


def test_legacy_ports_require_explicit_features_and_units():
    legacy = {"ports": ["Type-C", "雷电4 (40Gbps)", "USB 4.0", "支持PD充电", "HDMI 2.1"]}
    fields = specification_fields(legacy)
    assert fields["usb4"] is fields["usb_pd"] is fields["video_output"] is True
    assert (fields["thunderbolt_version"], fields["port_bandwidth_gbps"]) == (4, 40)
    assert legacy["ports"][1] == "雷电4 (40Gbps)"
    missing = specification_fields({"数据接口": "全功能 USB-C，雷电5", "硬盘接口": "PCIe 4.0 x4"})
    assert missing["thunderbolt_version"] == 5
    assert missing["usb4"] is missing["usb_pd"] is missing["video_output"] is None
    assert missing["port_bandwidth_gbps"] is None
    negative = specification_fields({"USB4接口": "不支持", "接口": "Type-C（不支持视频输出和PD充电）"})
    assert negative["usb4"] is negative["usb_pd"] is negative["video_output"] is False
    assert specification_fields({"接口": "不支持USB-C和HDMI"})["video_output"] is False
    mixed = specification_fields({"接口": "USB4和PD 100W均不支持"})
    assert mixed["usb4"] is mixed["usb_pd"] is False
    assert specification_fields({"接口": "不支持PD 100W和USB4"})["usb4"] is False
    denied = specification_fields({"接口": "无Type-C、HDMI和PD"})
    assert denied["video_output"] is denied["usb_pd"] is False
    assert specification_fields({"接口": "没有USB Type-C及USB4"})["usb4"] is False


@pytest.mark.parametrize("ports", [
    ["1×USB4", "1×HDMI2.1"], ["1 × USB4，1 × HDMI2.1"], ["USB4 × 1", "HDMI × 1"],
])
def test_port_counts_are_not_negative_markers(ports):
    fields = specification_fields({"ports": ports})
    assert fields["usb4"] is fields["video_output"] is True
    assert specification_fields({"数据接口": "USB4: ×"})["usb4"] is False


SOURCES = [
    (jd, "https://item.jd.com/12345.html"),
    (zol, "https://detail.zol.com.cn/notebook/index12345.shtml"),
    (pc, "https://product.pconline.com.cn/notebook/hp/12345.html"),
]


@pytest.mark.parametrize("module,url", SOURCES)
def test_live_parsers_keep_per_feature_text_and_link(module, url, monkeypatch, tmp_path):
    specs = {"键盘描述": "数字小键盘，选配背光键盘", "显卡类型": "集成显卡",
             "屏幕亮度": "HDR 1000nit，SDR 500nit", "接口": "雷电4 40Gbps，PD充电"}
    if module is jd:
        html = '<ul class="parameter2">' + "".join(f"<li>{k}:{v}</li>" for k, v in specs.items()) + "</ul>"
    else:
        html = "<table>" + "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in specs.items()) + "</table>"
    html += "<aside>推荐：背光键盘</aside>"
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RAW_HTML_DIR", raising=False)
    monkeypatch.setattr(module, "get_html", lambda _, detail, **kw: (BeautifulSoup(html, "html.parser"), detail))
    row = module.enrich_item(SimpleNamespace(headers={}), {"title": "轻薄本 RTX 4060", "source_url": url}, 0)
    assert row["source_url"] == url and row["spec_url"].startswith("https://")
    if module is zol:
        assert row["raw_html_saved"] is True
        assert (tmp_path / "data/raw_html/12345.html").read_text(encoding="utf8") == html
    assert row["numeric_keypad"] is True and row["keyboard_backlight"] is None
    assert row["keyboard_states"]["keyboard_backlight"] == "optional"
    assert row["dedicated_gpu_state"] == "conflict" and row["dedicated_gpu"] is None
    assert (row["brightness"], row["hdr_brightness"]) == (500, 1000)
    assert "HDR 1000nit" in row["evidence"]["brightness"]
    assert row["usb_pd"] is True and "雷电4" in row["evidence"]["ports"]


def test_oem_uses_only_the_specification_table():
    html = """<div id="tab_attr"><li title="键盘：数字小键盘"></li>
         <li title="屏幕规格：16英寸 400尼特"></li><li title="扩展接口：USB4"></li></div>
         <li title="键盘：背光键盘"></li><aside>可选 RTX 5090</aside>"""
    row = mach.parse_product(html, {"title": "机械师 2026 游戏本", "source_url": "https://www.machenike.com/product/1.html"})
    assert row["numeric_keypad"] is True and row["keyboard_backlight"] is None
    assert row["brightness"] == 400 and row["usb4"] is True
    assert row["dedicated_gpu"] is None


@pytest.mark.parametrize("module,url", SOURCES)
def test_http_failures_and_explicit_removal_are_not_listings(module, url, monkeypatch):
    def failed(*_, **kw):
        response = requests.Response()
        response.status_code = 403
        raise requests.HTTPError(response=response)
    card = dict(title="数字小键盘 背光键盘", source_url=url)
    monkeypatch.setattr(module, "get_html", failed)
    record = module.enrich_item(SimpleNamespace(headers={}), card.copy(), 0)
    assert record["crawl_warning"] == "detail_failed:http_403"
    assert record["numeric_keypad"] is record["keyboard_backlight"] is None
    off = BeautifulSoup("<h1>该商品已下架</h1>", "html.parser")
    monkeypatch.setattr(module, "get_html", lambda *_, **kw: (off, url))
    row = module.enrich_item(SimpleNamespace(headers={}), card.copy(), 0)
    assert row["crawl_warning"] == "detail_delisted"


def test_retry_after_cannot_overrun_source_deadline(monkeypatch):
    def before_request():
        pytest.fail("should not request again")
    before_request.deadline = 20
    monkeypatch.setattr("scripts.crawler_utils.time.monotonic", lambda: 10)
    monkeypatch.setattr("scripts.crawler_utils.time.sleep", lambda _: pytest.fail("should not sleep"))
    with make_session(before_request=before_request) as session:
        retry = session.get_adapter("https://").max_retries
        with pytest.raises(requests.Timeout):
            retry.sleep(SimpleNamespace(headers={"Retry-After": "60"}))
