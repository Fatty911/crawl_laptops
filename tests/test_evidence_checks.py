"""Evidence comparison never transfers a hardware claim between configurations."""
from copy import deepcopy
from itertools import permutations

from bs4 import BeautifulSoup
import pytest

from scripts import catalog_quality as quality, crawl_pconline as pc, crawl_zol as zol
from scripts.crawler_utils import parse_battery_wh, parse_weight_kg, specification_fields
from scripts.evidence_checks import cpu_edition_conflict, title_disagreements
from scripts.gap_evidence import _title_agrees
from scripts.merge_data import revalidate_payload


ZOL = "https://detail.zol.com.cn/notebook/index81.shtml"
PC = "https://product.pconline.com.cn/notebook/test/114.html"
STAMP = "2026-12-27T08:10:10+00:00"


@pytest.mark.parametrize("separator", ["/","／","–","—","至","~","或","-","〜"," / "])
def test_ranges_are_not_single_measurements(separator):
    assert parse_weight_kg("2.25"+separator+"2.30kg") is None
    assert parse_battery_wh("53"+separator+"91Wh") is None
    raw = "USB-C 10"+separator+"40Gbps"
    assert specification_fields({"接口":raw})["port_bandwidth_gbps"] is None
    issue, note = assess("port_bandwidth_gbps",[fact(40,raw), fact(40,"USB-C 40Gbps","PConline",PC)])
    assert issue is None and "范围" in note


@pytest.mark.parametrize("value",["16-32GB","16／32GB","16GB—32GB","512GB-1TB","512GB/1TB",
                                  "16——32GB","16GB--32GB","16GB 或 32GB","最大支持64GB"])
def test_capacity_alternatives_cannot_attest_a_sku(value):
    from scripts.crawler_utils import parse_capacity_gb
    from scripts.evidence_checks import title_capacities
    assert parse_capacity_gb(value) is None
    assert title_capacities(value) is None
    assert not _title_agrees(item(title=f"星舟 Pro (i7 14650HX/{value}/1TB)"))
    assert not _title_agrees(item(evidence={"memory_gb":value}))
    fields={k:[fact(v),fact(v,source="PConline",url=PC)] for k,v in
            {"memory_gb":32,"storage_gb":1024,"gpu":"RTX5060","dedicated_gpu":True,"cpu":"i7-14650HX"}.items()}
    fields["memory_gb"][1]["raw"]=value
    row=item(field_evidence=fields,source_urls={"ZOL":ZOL,"PConline":PC},atomic_source_names=["ZOL","PConline"])
    quality.resolve_reports(row)
    assert not row["multi_verified"]


def test_capacity_boundaries_keep_separate_ram_and_disk_and_reject_shared_unit_ranges():
    from scripts.crawler_utils import extract_brightness,parse_capacity_gb
    from scripts.evidence_checks import title_capacities
    assert title_capacities("i7-14650HX/16GB/512GB/RTX4060")== (16,512)
    assert title_capacities("32GB/1TB")== (32,1024)
    assert title_capacities("T16G 2026(32GB/1TB/RTX 5080-16G/4K)")==(32,1024)
    assert parse_capacity_gb("1TB SSD")==1024
    from scripts.crawler_utils import capacity_options
    assert not capacity_options("32GB/1TB/RTX 5080-16G/4K",title=True)
    assert not capacity_options("32GB/2TB(1TB+1TB)",title=True)
    assert capacity_options("32GB/512GB/1TB",title=True)
    assert parse_weight_kg("2.25——2.30kg") is None
    assert specification_fields({"接口":"USB-C 10--40Gbps"})["port_bandwidth_gbps"] is None
    assert extract_brightness("400-500尼特") is None
    kind,note=assess("color_gamut",[fact("95-100% DCI-P3"),fact("80% DCI-P3","", "PConline", PC)])
    assert kind is None and note


@pytest.mark.parametrize("gpu", ["RTX 4060-8G独显","RTX 4060-8GB版","RTX 4060 8GB","RTX 4060 Ti 8G独显","RTX4060 显存8GB"])
def test_vram_does_not_mask_ram_contradictions(gpu):
    from scripts.crawler_utils import title_capacities, capacity_options
    from scripts import crawl_zol, crawl_pconline
    title=f"测试本(i7 14650HX/16GB/1TB/{gpu})"
    assert not capacity_options(title,title=True)
    assert title_capacities(title)==(16,1024)
    assert not _title_agrees(item(title=title, memory_gb=32))
    assert title_capacities(gpu+" 1TB") is None
    for parse in (crawl_zol.title_spec_fields, crawl_pconline.title_fields):
        assert parse(title)["memory_gb"]==16 and parse(gpu+" 1TB")["memory_gb"] is None


@pytest.mark.parametrize("title", ["16GB 256GB/512GB","8GB 256GB/1TB","16G 256G/1T"])
def test_extra_storage_options_are_not_a_memory_drive_pair(title):
    from scripts.crawler_utils import capacity_options,title_capacities
    assert capacity_options(title, title=True)
    assert title_capacities(title) is None
    assert "configuration" in title_disagreements(item(title=title))


@pytest.mark.parametrize("phrase", ["不附带电源适配器","未带适配器","未附带充电器","不带有适配器"])
def test_negative_adapter_phrasing_is_not_a_positive(phrase):
    row=fact(2.25,phrase+"2.25kg")
    assert assess("weight_kg",[row,fact(2.3,"含适配器2.30kg","PConline",PC)])[0] is None
    assert assess("weight_kg",[row,fact(2.3,"裸机2.30kg","PConline",PC)])[0]=="cross_source"


def test_pixel_pair_is_not_a_marketing_name():
    assert assess("resolution",[fact("2.5K"),fact("2560x1600",None,"PConline",PC)])[0] is None
    assert assess("resolution",[fact("1920×1200"),fact("2560x1600",None,"PConline",PC)])[0]=="cross_source"


@pytest.mark.parametrize("raw, expected", [
    ("16GB(8GB×2)",16), ("16 GB（2 x 8 GB）",16), ("32GB(16GB+16GB)",32),
    ("16GB(8GB+16GB)",None), ("16GB(2×16GB)",None), ("8GB×2",None),
    ("16GB+16GB",None), ("32GB/64GB可选",None), ("16GB (8GB * 2)",16),
])
def test_ambiguous_sizing_does_not_fall_back_to_a_conflicting_title(raw, expected):
    from scripts import crawl_pconline as pc
    from scripts.crawler_utils import parse_capacity_gb
    assert parse_capacity_gb(raw)==expected
    title="星舟 Pro(i7-14650HX/32GB/1TB/RTX5060)"
    row=pc.apply_detail_specs(dict(title=title,**pc.title_fields(title)),
                              {"内存容量":raw,"硬盘容量":"1TB","处理器":"i7-14650HX"})
    assert row["memory_gb"]==expected
    assert ("memory_gb" in title_disagreements(row)) == (expected!=32)


def test_port_range_in_other_connector_does_not_hide_a_known_difference():
    readings=[fact(40,"USB-A 5Gbps；USB-C 10-40Gbps"),
              fact(20,"USB-A 10Gbps；USB-C 20Gbps","PConline",PC)]
    assert assess("port_bandwidth_gbps",readings)[0]=="cross_source"


@pytest.mark.parametrize("sep",["、","，","；"," / "," 和 ","+","  ","|","及"])
@pytest.mark.parametrize("reverse",[True,False])
def test_mixed_bounded_and_single_port_claims(sep,reverse):
    a=["USB-A 10Gbps","USB-C 10–40Gbps"]
    b=["USB-A 5Gbps","USB-C 20Gbps"]
    text=sep.join(a[::-1] if reverse else a)
    other=sep.join(b[::-1] if reverse else b)
    assert specification_fields({"接口":text})["port_bandwidth_gbps"]==10
    assert assess("port_bandwidth_gbps",[fact(10,text),fact(20,other,"PConline",PC)])[0]=="cross_source"


def test_numbered_port_after_a_range():
    for text in ("USB-C 10-40Gbps、2×USB-A 5Gbps","USB-C 10/20/40Gbps、2×USB-A 5Gbps",
                 "USB-C 10Gbps/40Gbps、2×USB-A 5Gbps"):
        assert specification_fields({"接口":text})["port_bandwidth_gbps"]==5


def fact(value, raw=None, source="ZOL", url=ZOL, stamp=STAMP):
    return dict(value=value, raw=raw, source=source, url=url, checked_at=stamp)


def item(**patch):
    return dict({
        "title": "星舟 Pro 2026(i7 14650HX/32GB/1TB/RTX5060)", "brand": "星舟",
        "cpu": "i7-14650HX", "gpu": "RTX5060", "dedicated_gpu": True,
        "memory_gb": 32, "storage_gb": 1024, "screen_size": 16, "refresh_rate": 165,
        "source": "ZOL", "source_url": ZOL, "source_urls": {"ZOL": ZOL},
        "atomic_source_names": ["ZOL"], "fetched_at": STAMP,
        "numeric_keypad": True, "keyboard_backlight": True,
        "evidence": {"numeric_keypad": "独立数字键盘", "keyboard_backlight": "背光键盘"},
    }, **patch)


def assess(field, reports):
    results = []
    for order in permutations(reports):
        facts = {field: list(order)}
        sku = item(source_urls={"ZOL": ZOL, "PConline": PC}, atomic_source_names=["ZOL", "PConline"],
                   field_evidence=deepcopy(facts))
        quality.resolve_reports(sku)
        assert sku["field_evidence"] == facts
        assert set(sku["conflicts"]) == set(sku["conflict_kinds"])
        results.append((sku["conflict_kinds"].get(field), sku["comparison_notes"].get(field, "")))
    assert len(set(results)) == 1
    return results[0]


@pytest.mark.parametrize("left,right", [
    ("2个USB-A 10Gbps，雷电4 40Gbps", "USB: 2个USB-C,3个USB-A 10Gbps"),
    ("左侧:1×USB-C 40Gbps", "右侧:1×USB-C 10Gbps"),
    ("USB-C 40Gbps，USB-C 10Gbps", "USB-C 10Gbps"),
    ("USB-C 40Gbps", "USB-C 10Gbps（选配）"),
    ("雷电4 40Gbps", None),
])
def test_rate_ranges_are_not_a_comparison_of_independent_maxima(left, right):
    kind, note = assess("port_bandwidth_gbps", [fact(40, left), fact(10, right, "PConline", PC)])
    assert kind is None and note


def test_conflicting_rates_for_same_connector_even_with_equal_maximum():
    rows = [fact(40, "USB-A 10Gbps；雷电4 40Gbps"), fact(40, "Type-A 5Gbps；Thunderbolt4 40Gbps", "PConline", PC)]
    assert assess("port_bandwidth_gbps", rows)[0] == "cross_source"


@pytest.mark.parametrize("key,first,second", [
    ("screen_type", "IPS", "LCD屏"), ("screen_type", "IPS", "Mini LED"),
    ("screen_type", "AMOLED", "OLED"), ("screen_type", "MiniLED", "Mini LED屏"),
    ("color_gamut", "100%DCI-P3", "100% DCI-P3"), ("color_gamut", "100%", "100% DCI-P3"),
    ("color_gamut", "100%sRGB", "90% DCI-P3"), ("color_gamut", "100%sRGB", "sRGB:100%"),
    ("color_gamut", "100% DCI-P3 容积", "97% DCI-P3 覆盖"),
    ("weight_kg", "2300g", "2.30千克"), ("battery_wh", "65000mWh", "65瓦时"),
])
def test_alias_compatible_and_not_comparable_claims_keep_explanation(key, first, second):
    kind, note = assess(key, [fact(first), fact(second, None, "PConline", PC)])
    assert kind is None and note


@pytest.mark.parametrize("key,first,second", [
    ("screen_type", "IPS", "OLED"), ("screen_type", "IPS", "VA"),
    ("color_gamut", "98% DCI-P3", "100%DCI-P3"), ("weight_kg", 2.25, 2.3),
    ("battery_wh", 35, 53), ("brightness", 400, 500), ("refresh_rate", 120, 165),
])
def test_two_native_readings_still_disagree_without_rounding(key, first, second):
    kind, note = assess(key, [fact(first), fact(second, None, "PConline", PC)])
    assert kind == "cross_source" and "原文" in note


@pytest.mark.parametrize("left,right", [
    ("IPS", "VA屏"), ("IPS雾面屏", "TN面板"), ("VA广视角", "TN屏幕"),
    ("ＶＡ显示屏", "OLED屏幕"), ("AMOLED屏幕", "IPS技术"),
])
def test_native_panel_conflicts_with_chinese_suffix(left, right):
    assert assess("screen_type", [fact(left), fact(right, None, "PConline", PC)])[0] == "cross_source"


@pytest.mark.parametrize("second", ["VA或IPS可选", "VA/TN", "非VA屏", "PHILIPS显示屏", "其它面板"])
def test_ambiguous_and_marketing_panel_labels_are_not_claims(second):
    kind, note = assess("screen_type", [fact("OLED"), fact(second, None, "PConline", PC)])
    assert kind is None and note


@pytest.mark.parametrize("first,second", [
    ("旅行重量 2.25kg", "旅行重量 2300克"), ("裸机重量2.25kg", "不含适配器 2.30kg"),
    ("整包重量 2250g", "包装重量 2.30kg"), ("含适配器2.25kg", "含电源 2.30kg"),
    ("不含电源适配器 2.25千克", "未包含充电器 2.30公斤"),
    ("含原装电源适配器 2250克", "包含适配器 2300g"),
    ("不含适配器2.25kg", "不含适配器2.30kg"),
    ("旅行重量（含适配器）2.25kg", "旅行重量 2.30kg（含电源适配器）"),
])
def test_comparable_weight_scopes_retain_actual_differences(first, second):
    result = assess("weight_kg", [fact(2.25, first), fact(2.3, second, "PConline", PC)])
    assert result[0] == "cross_source"


@pytest.mark.parametrize("first,second", [
    ("不含适配器 2.25kg", "含适配器 2.30kg"), ("不包括电源 2.25kg", "包括电源 2.30kg"),
    ("裸机重量2.25kg", "旅行重量 2.30kg"), ("含电源 2.25kg", "含包装 2.30kg"),
    ("裸机重量或旅行重量 2.25kg", "裸机重量2.30kg"), ("含适配器 2.25kg", "2.30kg"),
    ("是否含适配器未知 2.25kg", "含适配器2.30kg"), ("含电源 2.25kg", "不含电源 2.30kg"),
    ("包装重量 2.25kg", "包装与裸机重量 2.30kg"), ("适配器重量 2.25kg", "主机重量 2.30kg"),
    ("裸机重量 2.25kg", "旅行与裸机重量 2.30kg"), ("裸机重量2.25kg", "包装与裸机重量2.30kg"),
])
def test_distinct_or_ambiguous_weighing_scopes_keep_the_reason(first, second):
    kind, note = assess("weight_kg", [fact(2.25, first), fact(2.3, second, "PConline", PC)])
    assert kind is None and note


def test_colour_space_in_label_and_brightness_scope():
    assert assess("color_gamut", [fact("100%", "DCI-P3色域: 100%"),
                                  fact("98% DCI-P3", None, "PConline", PC)])[0] == "cross_source"
    assert assess("brightness", [fact(400, "亮度:400nit"), fact(600, "HDR峰值: 600nit", "PConline", PC)])[0] is None
    assert assess("brightness", [fact(400, "亮度:400nit；HDR: 600nit"),
                                 fact(500, "亮度: 500nit", "PConline", PC)])[0] == "cross_source"


def test_mixed_measurement_scopes_do_not_override_units_or_processor_qualifiers():
    assert assess("weight_kg", [fact(2.25, "2.25kg"), fact(2.9, "旅行重量2.9kg", "PConline", PC)])[0] is None
    assert assess("battery_wh", [fact(53, "53Wh"), fact(5000, "5000mAh", "PConline", PC)])[0] is None
    assert assess("cpu", [fact("Ultra9 295HX", "Ultra 9 295HX Plus"),
                          fact("Ultra 9 295HX", "Ultra9 295HX","PConline",PC)])[0] == "cross_source"


def test_historical_or_unbound_claims_are_not_an_independent_source():
    legacy = fact(2.25, source="历史合并记录")
    fresh = fact(2.3, "2.30kg", "PConline", PC)
    assert assess("weight_kg", [legacy, fresh])[0] == "historical"
    assert assess("weight_kg", [legacy, fresh, fact(2.25)])[0] == "cross_source"
    assert assess("weight_kg", [fact(2.25), fact(2.3)])[0] == "within_source"
    for invalid in (dict(fresh, url=ZOL), dict(fresh, checked_at=None), dict(fresh, url=PC+"?other")):
        assert assess("weight_kg", [fact(2.25), invalid])[0] == "uncertain"


@pytest.mark.parametrize("patch,field", [
    ({"cpu":"i7 13650HX"}, "cpu"), ({"evidence":{"cpu":"i3 14650HX"}}, "cpu"),
    ({"memory_gb":16}, "memory_gb"), ({"storage_gb":512}, "storage_gb"),
    ({"title":"星舟 Pro 16英寸", "screen_size":14}, "screen_size"),
    ({"title":"星舟 Pro (144Hz)"}, "refresh_rate"),
    ({"title":"星舟 Pro (1920x1200)", "resolution":"2560×1600"}, "resolution"),
])
def test_title_mismatches_do_not_change_the_underlying_reading(patch, field):
    sku = item(**patch)
    before = deepcopy(sku)
    assert field in title_disagreements(sku)
    assert not _title_agrees(sku)
    assert sku == before


def test_revalidation_detects_previously_invisible_capacity_disputes_and_preserves_keyboard():
    sku = item(memory_gb=16, storage_gb=512)
    payload, rejected = revalidate_payload({"items":[sku]})
    assert not rejected
    current, = payload["items"]
    assert current["conflict_kinds"] == {"memory_gb":"within_source", "storage_gb":"within_source"}
    assert not current["multi_verified"] and current["numeric_keypad"] and current["keyboard_backlight"]
    assert revalidate_payload(payload) == (payload, [])


def test_title_comparison_distinguishes_format_from_processor_edition():
    assert _title_agrees(item(title="星舟 R9000X 2026(i7 14650HX/32GB/1TB/RTX5060)", resolution="2560×1600"))
    assert _title_agrees(item(title="星舟 Pro", cpu="14650HX", evidence={"cpu":"Intel 酷睿i7 14650HX"}))
    assert not _title_agrees(item(title="星舟 Pro", cpu="13650HX", evidence={"cpu":"Intel 酷睿i7 14650HX"}))
    title = "星舟 Pro(U9 295HX Plus/32GB/1TB/RTX5060)"
    plus = item(title=title, cpu="Ultra 9 Processor 295HX", evidence={"cpu":"Intel Core Ultra 9 295HX Plus"})
    assert _title_agrees(plus)
    assert not _title_agrees(dict(plus, evidence={"cpu":"Intel Core Ultra 9 295HX"}))
    assert cpu_edition_conflict(plus, item(cpu="Ultra 9 295HX", title="星舟 Pro"))
    assert cpu_edition_conflict(item(cpu="R9 9955HX 3D"), item(cpu="R9 9955HX"))
    assert not cpu_edition_conflict(plus, deepcopy(plus))


def test_legacy_gpu_cannot_clear_or_relabel_a_dispute():
    readings = [fact("RTX5060", source="历史合并记录"), fact("RTX5050", source="历史合并记录")]
    sku = item(field_evidence={"gpu":readings})
    quality.resolve_reports(sku)
    assert sku["dedicated_gpu"] is None and sku["gpu_conflict"]
    assert sku["conflict_kinds"] == {"gpu":"historical","dedicated_gpu":"historical"}
    assert not sku["multi_verified"]


def test_clashing_native_gpu_models_stay_with_the_actual_source():
    readings = [fact("RTX5060"), fact("RTX5050"), fact("RTX5060", None, "PConline", PC)]
    sku = item(source_urls={"ZOL":ZOL,"PConline":PC}, field_evidence={"gpu":readings})
    quality.resolve_reports(sku)
    assert sku["conflict_kinds"]["gpu"] == "within_source"
    sku = item(source_urls={"ZOL":ZOL,"PConline":PC},
               field_evidence={"gpu":[fact("RTX5050"), fact("RTX5060", None,"PConline",PC)]})
    quality.resolve_reports(sku)
    assert sku["conflict_kinds"]["gpu"] == "cross_source"


def test_explicit_measurements_and_scoped_input_text(monkeypatch):
    assert parse_weight_kg("2300 克") == parse_weight_kg("约 2.30kg") == 2.3
    assert parse_weight_kg("2300") is parse_weight_kg("2.25kg 或 2.3kg") is None
    assert parse_battery_wh("3芯，53000mWh") == 53
    assert parse_battery_wh("5000mAh") is parse_battery_wh("53Wh / 91Wh") is None
    specs = {"笔记本重量":"2.30kg", "电池容量":"53000mWh", "屏幕类型":"IPS", "DCI-P3色域":"100%",
             "内存容量":"32GB", "硬盘容量":"1TB", "屏幕刷新率":"165Hz", "屏幕分辨率":"2560×1600"}
    title = item()["title"]
    html = "<table>"+"".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k,v in specs.items())+"</table>"
    soup = BeautifulSoup(html, "html.parser")
    monkeypatch.setattr(zol, "get_html", lambda session,url,**kw: (soup,url))
    monkeypatch.setattr(zol, "save_raw_response", lambda *args:True)
    for row in [pc.apply_detail_specs(dict(title=title, **pc.title_fields(title)), specs),
                zol.enrich_item(None, dict(title=title, source_url=ZOL), 0)]:
        assert row["weight_kg"] == 2.3 and row["battery_wh"] == 53
        assert "DCI-P3" in row["evidence"]["color_gamut"]
        assert "2.30kg" in row["evidence"]["weight_kg"]
        assert "53000mWh" in row["evidence"]["battery_wh"]
        assert "32GB" in row["evidence"]["memory_gb"]
