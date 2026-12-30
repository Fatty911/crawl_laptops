"""Representative server-rendered vendor pages without executable site content."""
from datetime import datetime, timezone
from html import escape
import json
import time

from bs4 import BeautifulSoup
import requests

from scripts import oem_catalogs as sites, oem_asus as asus, oem_collect as collect, oem_evidence as evidence
from scripts.oem_storefronts import HP, MR

HP_URL = HP+"hp-omen-max-16-inch-gaming-laptop-xy1234tx-abc12pa.html"
NAME = "惠普 (HP) HyperX 暗影精灵MAX 16英寸游戏笔记本电脑 xy1234TX - 黑色"
MR_URL = MR+"products/long16ultra"
WHEN = "2026-12-30T03:00:00Z"


def page(url, body, title="测试"):
    return BeautifulSoup(f'<title>{title}</title><link rel="canonical" href="{url}">{body}', "html.parser")


def sheet(**updates):
    fields = {"产品名称":NAME+" - 16 英寸 (ABC12PA)", "SKU":"ABC12PA", "产品类型":"笔记本电脑",
              "处理器":"第二代英特尔®酷睿™ Ultra 9-290HX Plus 处理器", "显卡":"NVIDIA® GeForce RTX™ 5080 独立显卡",
              "内存（标配）":"32 GB DDR5-6400 MT/s (2 x 16 GB)，最大支持 64 GB", "内存布局":"2 x 16 GB",
              "硬盘说明":"1 TB PCIe 5.0 固态硬盘", "显示屏":"16 英寸、2.5K (2560 x 1600)、240 Hz 刷新率",
              "电池类型":"6芯 83 瓦时锂离子聚合物电池", "重量":"2.98 千克", "重量说明（公制）":"重量依配置而异"}
    fields.update(updates)
    rows = "".join(f'<dl class="product-spec-attribute"><dd data-th="{key}"><h4 class="value">{escape(value)}</h4>'
                   '</dd></dl>' for key,value in fields.items())
    return page(HP_URL, f"<h1>{NAME}</h1>"+rows, fields["产品名称"]+" - 中国惠普官方商城")


def test_hp_native_sku_and_store_routing():
    root = sites.SEEDS["惠普"][0]
    path = HP_URL[len(HP):]
    links = [HP+"laptops-tablets/personal-laptops/omen-laptops/"+path, HP_URL+"?ref=x",
             HP_URL.replace(".cn/", ".cn.other/"), HP+"abc/../"+path]
    soup = page(root,"".join(f'<a class="product-item-link" href="{u}">{NAME}</a>' for u in links))
    assert sites.discover("惠普",root,soup) == [(HP_URL,"惠普HyperX 暗影精灵MAX 16")]
    col, = sites.columns("惠普",HP_URL,sheet())
    assert col["memory"]=="32GB" and "weight" not in col
    row = dict(brand="惠普", title="惠普HyperX 暗影精灵MAX 16(Ultra 9 290HX Plus/32GB/1TB/RTX5080)",
               cpu="Ultra 9 290HX", gpu="RTX 5080", dedicated_gpu=True, memory_gb=32, storage_gb=1024,
               screen_size=16, resolution="2560×1600", refresh_rate=240, battery_wh=83)
    c = dict(col, brand="惠普", url=HP_URL, sha256="a"*64, checked_at=WHEN)
    now = datetime(2026,12,30,4,tzinfo=timezone.utc)
    result = evidence.apply_columns({"items":[row]},[c],now)
    assert result["sku"]==1 and row["manufacturer_evidence"]["battery_wh"]["value"]==83
    for changes in ({"SKU":"OTHER"},{"产品类型":"台式机"},{"内存布局":"2 x 32 GB"},
                    {"内存（标配）":"32 GB / 64 GB"},{"显卡":"可选 RTX 5090"},{"显示屏":""}):
        assert not sites.columns("惠普",HP_URL,sheet(**changes))
    soup = sheet()
    soup.link["href"] = HP
    assert not sites.columns("惠普",HP_URL,soup)
    assert not sites.columns("惠普",HP_URL.replace("1234","5678"),sheet())


def mr_page(path, extra=""):
    refs = [["ShallowReactive",1], {"path":2},path,{"direct_to":4,"title":5},"/products/long16ultra","苍龙 16 Ultra"]
    return page(MR, f'<script id="__NUXT_DATA__" type="application/json">{json.dumps(refs)}</script>'+extra,
                "苍龙 16 Ultra - 机械革命")


def test_mechrevo_binds_route_heading_support_and_never_joins_options():
    link = '<a href="/cn/products/long16ultra">详情</a><a href="//other.test/cn/products/a">其它</a>'
    assert sites.discover("机械革命",MR,mr_page("/",link)) == [(MR_URL,"机械革命苍龙 16 Ultra")]
    body = """<div class="product-detail-page"><h3 class="product-name">苍龙 16 Ultra</h3>
        <div class="nav-links"><a href="/cn/products/long16ultra/supports">技术支持</a></div>
        <div class="cpu-top-left"><div class="title3">至高AMD 锐龙9 9955HX3D移动处理器</div></div>
        <div class="choice-tags"><div class="choice-tag">RTX 5090</div><div class="choice-tag">RTX 5070Ti</div></div>
        <div class="battery-part"><div class="extra-subtitle">超强420W SiC适配器 99Wh高密度大电池</div></div></div>"""
    path = "/products/long16ultra"
    c, = sites.columns("机械革命",MR_URL,mr_page(path,body))
    assert c["family_only"] and c["battery"]=="99Wh高密度大电池"
    assert not sites.columns("机械革命",MR_URL,mr_page(path+"2",body))
    for bad in (body.replace("supports","other"),body.replace("99Wh","99W"),body*2):
        assert not sites.columns("机械革命",MR_URL,mr_page(path,bad))


def test_asus_chassis_rotate_and_covered_links_move_back():
    rows=[dict(brand="华硕",title="华硕天选测试",screen_size=size,cpu=cpu,source_count=1)
          for size,cpu in ((16,"Ryzen 9"),(15.6,"Intel Ultra 9"),(18,"Ryzen 9"))]
    a = asus.family_pages(rows, 2026, 0)
    assert len({url.split("/")[-3].rsplit("-",1)[0] for url in a[:3]})==3
    b = asus.family_pages(rows,2026,1)
    assert a != b and set(a)==set(b)
    rows[0]["manufacturer_evidence"]={"weight_kg":{"url":a[0]}}
    assert asus.family_pages(rows,2026,0)[-1] == a[0]


def test_transport_retry_is_bounded_and_not_for_denial_or_certificate_errors():
    class Session:
        def __init__(self,error):
            self.calls=[]
            self.error=error
        def get(self,url,**kwargs):
            self.calls.append(url)
            if len(self.calls)==1:
                raise self.error
            resp=requests.Response()
            resp.url=url
            resp.status_code=403
            resp._content=b""
            resp._content_consumed=True
            return resp
    for error,repeat in ((requests.Timeout(),True),(requests.exceptions.SSLError("CERTIFICATE_VERIFY_FAILED"),False)):
        session=Session(error)
        collect.collect_documents([dict(brand="惠普",title="惠普测试本")],session,time.monotonic()+300,
                                  "20261230","a"*40,lambda:2)
        assert len(session.calls)==2 and (session.calls[0]==session.calls[1])==repeat
