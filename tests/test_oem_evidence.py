"""Synthetic catalogue columns check scope, authenticity and source independence."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import time

from bs4 import BeautifulSoup
import pytest
import requests

from scripts import oem_asus as asus, oem_documents as documents, oem_evidence as checks, oem_collect as crawler

ASUS = "华硕"
ROOT = "https://www.asus.com.cn/laptops/for-gaming/tuf-gaming/"
URL = ROOT+"notebook-test-2025/techspec/"
DAY = "20261229"
NOW = datetime(2026,12,29,2,tzinfo=timezone.utc)
REV = "b"*40


def item():
    return dict(brand=ASUS,title="华硕测试本7 Pro(锐龙9 9955HX/32GB/1TB/RTX5070Ti)",
                cpu="Ryzen 9 9955HX",gpu="NVIDIA RTX 5070 Ti",dedicated_gpu=True,
                screen_size=18,resolution="2560×1600",refresh_rate=300,memory_gb=32,storage_gb=1024,
                source_url="https://detail.zol.com.cn/notebook/index444.shtml",
                source_count=1,atomic_source_names=["ZOL"],weight_kg=2.8,battery_wh=90,
                conflicts={"weight_kg":"different sources"},keyboard_backlight=True,numeric_keypad=True)


def sheet():
    rows = {
        "型号":["ZY123FR","ZY123FM"],
        "处理器":["AMD Ryzen™ 9 9955HX 处理器"]*2,
        "显卡":["GeForce RTX™ 5070 Ti 笔记本电脑 GPU","RTX 5070"],
        "屏幕":["18英寸, 2.5K (2560 x 1600, WQXGA), 刷新率:300Hz"]*2,
        "内存":["16GB DDR5 SO-DIMM x 2, 出货规格最大支持:64GB","16GB DDR5"],
        "硬盘":["1TB PCIe® 4.0 NVMe™ M.2 SSD"]*2,
        "重量(约)":["约 2.80 Kg","约 2.70 Kg"],
        "电池":["90WHrs","76WHrs"],
    }
    content=f'<title>华硕测试本7 Pro丨笔记本电脑丨华硕 - 规格参数</title><link rel="canonical" href="{URL}"><main>'
    for name,cells in rows.items():
        content+='<div><div><div class="rowTableTitle">'+name+'</div></div><div class="rowTableItemViewBox"><div>'
        content+=''.join(f'<div class="test__rowTableItems__key"><p>{c}</p></div>' for c in cells)
        content+='</div></div></div>'
    return content+"</main>"


def bundle():
    doc=documents.packet(URL,sheet().encode(),NOW.isoformat())
    return dict(schema=1,period=DAY,producer=REV,pages=[doc])


def parsed():
    return documents.extract(bundle(),DAY,REV,NOW)[0]


def test_select_only_the_applicable_column_never_use_disputed_measurement_to_match():
    cols=parsed()
    assert len(cols)==2
    a=item()
    before=deepcopy(a)
    data={"items":[a]}
    assert checks.apply_columns(data,cols,NOW)=={"linked":1,"sku":1}
    facts=a.pop("manufacturer_evidence")
    assert a==before
    assert facts["weight_kg"]["model"]=="ZY123FR"
    assert facts["weight_kg"]["status"]=="confirmed" and facts["weight_kg"]["value"]==2.8
    assert facts["battery_wh"]["value"]==90
    assert "brightness" not in facts
    a["weight_kg"]=2.7
    checks.apply_columns(data,cols,NOW)
    assert a["weight_kg"]==2.7 and a["manufacturer_evidence"]["weight_kg"]["status"]=="disagrees"
    assert a["manufacturer_evidence"]["weight_kg"]["value"]==2.8
    assert a["source_count"]==1 and "official_verified" not in a and "multi_verified" not in a


@pytest.mark.parametrize("change", [
    {"title":"华硕测试本7 Pro Max(锐龙9 9955HX/32GB/1TB/RTX5070Ti)"},
    {"brand":"ROG"},{"memory_gb":64},{"refresh_rate":240},{"storage_gb":2048},
    {"cpu":"Ryzen 9 9955HX3D"},{"gpu":"RTX 5070"},{"gpu_conflict":True},
    {"configuration_ambiguous":True},{"screen_size":16},{"resolution":"1920x1200"},
    {"conflicts":{"gpu":"disputed"}},
])
def test_neighbour_variants_never_receive_the_exact_badge(change):
    row=dict(item(),**change)
    result=checks.apply_columns({"items":[row]},parsed(),NOW)
    assert not result.get("sku")


def test_missing_or_ambiguous_columns_and_reverse_collisions_cannot_confirm():
    a,b=parsed()
    row=item()
    payload={"items":[row]}
    checks.apply_columns(payload,[a,dict(a,model="VARIANT",weight="约 2.70 Kg")],NOW)
    fact=row["manufacturer_evidence"]["weight_kg"]
    assert fact["scope"]=="series" and fact["status"]=="ambiguous" and fact["value"] is None
    for x in (dict(a,storage=""), dict(a,memory="16GB\n16GB x 2"),dict(a,cpu="R9 9955HX\nR9 8945HS"),
              dict(a,family_only=True),dict(a, display=a["display"]+" / 240Hz")):
        assert not checks.apply_columns({"items":[item()]},[x],NOW).get("sku")
    assert not checks.apply_columns({"items":[item(),item()]},[a,b],NOW).get("sku")
    assert not checks.apply_columns({"items":[item()]},[dict(a,variant="限定色")],NOW).get("linked")


@pytest.mark.parametrize("scope", ["sku","series"])
@pytest.mark.parametrize("patch", [
    {"dedicated_gpu":None}, {"dedicated_gpu":False}, {"dedicated_gpu":1}, {"gpu_conflict":True},
    {"configuration_ambiguous":True}, {"conflicts":{"memory_gb":"mismatch"}},
    {"evidence":{"cpu":"Ryzen 7 8700H"}}
])
def test_carry_requires_the_same_eligibility_for_both_scopes(scope,patch):
    row=item()
    payload={"items":[row]}
    checks.apply_columns(payload,[dict(c,family_only=scope=="series") for c in parsed()],NOW)
    assert row["manufacturer_evidence"]["weight_kg"]["scope"]==scope
    row.update(patch)
    assert not checks.apply_columns(payload,[],NOW)
    assert "manufacturer_evidence" not in row


def test_new_competing_variant_invalidates_carried_check():
    row=item()
    payload={"items":[row]}
    checks.apply_columns(payload,parsed(),NOW)
    assert checks.apply_columns(payload,[],NOW)["sku"]==1
    payload["items"].append(dict(item(),source_url="https://detail.zol.com.cn/notebook/index555.shtml"))
    assert not checks.apply_columns(payload,[],NOW)


def test_expiry_identity_and_binding():
    row=item()
    payload={"items":[row]}
    checks.apply_columns(payload,parsed(),NOW)
    assert not checks.apply_columns(payload,[],NOW+timedelta(days=91))
    assert "manufacturer_evidence" not in row
    checks.apply_columns(payload,parsed(),NOW)
    row["memory_gb"]=16
    assert not checks.apply_columns(payload,[],NOW)
    assert not checks.apply_columns({"items":[item()]},parsed(),NOW-timedelta(hours=1))


@pytest.mark.parametrize("change", ["url","digest","timestamp","future","period","producer","duplicate","bad_gzip"])
def test_bundle_provenance_is_checked_before_parsing(change):
    data=bundle()
    doc=data["pages"][0]
    if change=="url": doc["url"]=URL.replace("www.asus.com.cn","www.asus.com.cn.invalid")
    if change=="digest":doc["sha256"]="0"*64
    if change=="timestamp":doc["checked_at"]="2026-12-28T00:00:00Z"
    if change=="future":doc["checked_at"]="2026-12-29T14:00:00Z"
    if change=="period":data["period"]="20261220"
    if change=="producer":data["producer"]="a"*40
    if change=="duplicate":data["pages"].append(deepcopy(doc))
    if change=="bad_gzip":doc["body"]="QUJD"
    with pytest.raises((ValueError,OSError)):
        documents.extract(data,DAY,REV,NOW)


def test_parser_rejects_shifted_cells_duplicate_models_and_canonical_mismatch():
    def read(html):
        return asus.columns(ASUS,URL,BeautifulSoup(html,"html.parser"))
    assert read(sheet())
    for invalid in (sheet().replace("ZY123FR","ZY123FM"),sheet().replace(URL,ROOT),
                    sheet().replace('<div class="test__rowTableItems__key"><p>约 2.80 Kg</p></div>','')):
        assert not read(invalid)
    links=asus.discover(ASUS,ROOT,BeautifulSoup(
        f'<a href="{URL}">测试</a><a href="//foreign.invalid/">other</a>',"html.parser"))
    assert links==[(URL,"测试")]


def test_discovery_deadline_and_denials_do_not_trigger_retries(monkeypatch):
    seen=[]
    class Session:
        def get(self,url,**kwargs):
            assert not kwargs["allow_redirects"] and kwargs["timeout"]<=20
            seen.append(url)
            result=requests.Response()
            result.status_code=429
            result.url=url
            result._content=b""
            result._content_consumed=True
            return result
    for delay in (1,300):
        batch=crawler.collect_documents([item()],Session(),time.monotonic()+delay,DAY,REV,lambda:2)
        assert not batch["pages"]
    assert len(seen)==1
