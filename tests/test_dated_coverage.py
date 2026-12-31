"""A historical listing can contribute its own dated readings, never its price or a borrowed identity."""
from copy import deepcopy
from scripts import catalog_quality as quality, zol_provenance as zol, pc_focus, merge_data as merge
from scripts.gap_evidence import attach_links

ZOL="https://detail.zol.com.cn/notebook/index6999.shtml"
PC="https://product.pconline.com.cn/notebook/msi/10000.html"
STAMP="2026-10-01T08:00:00Z"


def sample():
    title="微星样机16 2025(Ultra 7 255HX/16GB/1TB/RTX5060)"
    raw=dict(cpu="英特尔 酷睿Ultra 7 255HX",gpu="独立显卡 NVIDIA RTX 5060")
    row=dict(brand="微星",title=title,cpu="Ultra 7 255HX",gpu="NVIDIA RTX 5060",dedicated_gpu=True,
             memory_gb=16,storage_gb=1024,screen_size=16,refresh_rate=165,resolution="2560×1600",
             source_url=ZOL,source_product_id="6999",spec_url="https://detail.zol.com.cn/7/6999/param.shtml",
             fetched_at=STAMP,source="ZOL",atomic_source_names=["ZOL"],evidence=raw)
    item=dict(deepcopy(row),source="PConline+ZOL",atomic_source_names=["ZOL","PConline"],
              source_urls={"ZOL":ZOL,"PConline":PC},numeric_keypad=True,keyboard_backlight=True)
    peer=dict(row,source="PConline",source_product_id="10000",source_url=PC,atomic_source_names=["PConline"],
              spec_url=PC[:-5]+"_detail.html",gap_target=True,evidence=dict(raw,pc_model=title[2:],
              memory_gb="16GB",storage_gb="1TB",pc_year="2025年"))
    quality.add_observation(item,peer,"PConline")
    return row,peer,item


def test_native_recovery_requires_full_binding_and_never_redates():
    row,_,item=sample()
    assert not item["multi_verified"]
    for patch in ({"title":row["title"]+" Pro"},{"source_product_id":"1"},{"fetched_at":"2026-11-01T01:00:00Z"},
                  {"storage_gb":512},{"dedicated_gpu":None},{"screen_size":15},{"gpu":"RTX 5060 Ti"},
                  {"evidence":dict(row["evidence"],cpu="Ultra 7 255H")},{"evidence":dict(row["evidence"],memory_gb="32GB")},
                  {"resolution":"1920×1200"},{"cache_fallback":True},{"atomic_source_names":["JD"]}):
        attempt=deepcopy(item)
        zol.restore_core(attempt,{ZOL:dict(row,**patch)})
        assert attempt==item
    base=dict(row,price=1)
    zol.restore_core(item,{ZOL:base})
    assert item["multi_verified"] and item["core_sources"]==["PConline","ZOL"]
    assert item["archive_evidence"]["checked_at"]==STAMP and item.get("price") is None
    assert all(r['checked_at']==STAMP for rows in item["field_evidence"].values() for r in rows)
    assert "商品标题标注" in item["archive_evidence"]["readings"]["memory_gb"]["raw"]
    assert not any(e["source"]=="ZOL" for entries in item["field_evidence"].values() for e in entries)
    later=deepcopy(item)
    quality.remember_value(later,"memory_gb",32,"PConline",PC,"2026-11-01T01:00:00Z")
    quality.resolve_reports(later)
    assert "memory_gb" not in later["conflicts"] and not later["multi_verified"]
    saved=deepcopy(item)
    zol.restore_core(item,{ZOL:base})
    assert item==saved


def test_history_is_separate_bounded_and_preserves_current_disputes():
    item=dict(source_urls={"ZOL":ZOL})
    for day in [1,3,2,4,5]:
        quality.remember_value(item,"brightness",day*100,"ZOL",ZOL,f"2026-10-0{day}T01:00:00Z")
    assert [r['value'] for r in item['field_history']['brightness']]==[400,300,200]
    assert [r['value'] for r in item['field_evidence']['brightness']]==[500]
    quality.remember_value(item,"brightness",450,"ZOL",ZOL,"2026-10-05T01:00:00Z")
    assert len(item['field_evidence']['brightness'])==2
    quality.resolve_reports(item)
    assert item["conflict_kinds"]["brightness"]=="within_source"
    old=deepcopy(item["field_history"])
    quality.collect_reports(item,[deepcopy(item)])
    assert item["field_history"]==old
    quality.remember_value(item,"brightness",600,"ZOL",ZOL,"2026-10-06T01:00:00Z")
    quality.resolve_reports(item)
    assert not item["conflicts"] and [e["value"] for e in item["field_evidence"]["brightness"]]==[600]
    assert {e["value"] for e in item["field_history"]["brightness"] if e["checked_at"].startswith("2026-10-05")}=={500,450}
    assert not quality.remember_value(item,"brightness",450,"ZOL",ZOL,"2026-10-05T01:00:00Z")
    quality.remember_value(item,"numeric_keypad",False,"ZOL",ZOL,STAMP)
    quality.remember_value(item,"numeric_keypad",True,"ZOL",ZOL,"2026-10-07T01:00:00Z")
    assert quality.keyboard_status(item,"numeric_keypad")=="conflict"


def test_model_year_is_explicit_and_separate_from_configuration_and_chip_suffix():
    row,peer,_=sample()
    item=dict(row,source_urls={"ZOL":ZOL})
    short=peer["title"].replace("2025","25年款")
    pc=dict(peer,title=short,evidence=dict(peer["evidence"],pc_model=short[2:]))
    assert merge.explicit_model_years("测试 16 25")=="测试 16 25"
    assert pc_focus.family_hint(pc)==pc_focus.family_hint(item)
    assert pc_focus.family_hint(dict(item,brand="惠普",title="HP(惠普)星云 16 25款"))==pc_focus.family_hint(
        dict(item,brand="惠普",title="惠普星云 16 2025"))
    def apply(target,card):
        return attach_links({"items":[deepcopy(target)],"sources":["ZOL"]},
                            dict(period="20261001",sources={"PConline":[card]}))["added_links"]
    assert apply(item,pc)=={"PConline":1}
    book="ThinkBook 16p 2025(Ultra7 255HX/16GB/1TB/RTX5060)"
    dual=dict(peer,brand="联想",title="联想"+book,evidence=dict(peer["evidence"],pc_model=book),
              source_url=PC.replace("/msi/","/thinkbook/"),spec_url=peer["spec_url"].replace("/msi/","/thinkbook/"))
    notebook=dict(item,brand="ThinkBook",title=book)
    assert pc_focus.family_hint(dual)==pc_focus.family_hint(notebook)
    assert apply(notebook,dual)=={"PConline":1}
    assert not apply(dict(notebook,brand="ThinkPad"),dual)
    assert not apply(notebook,dict(dual,source_url=PC,spec_url=peer["spec_url"]))
    assert not apply(item,dict(pc,evidence=dict(pc["evidence"],pc_year="2024年")))
    for patch in (dict(refresh_rate=240),dict(memory_gb=32),dict(gpu="RTX5060Ti"),dict(title=row["title"].replace("2025","2024"))):
        assert not apply(dict(item,**patch),pc)
