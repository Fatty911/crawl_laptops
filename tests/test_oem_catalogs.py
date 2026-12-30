"""Offline brand catalogues, keeping product identities isolated from marketing cards."""
from html import escape
import json

from bs4 import BeautifulSoup
import pytest

from scripts.oem_catalogs import SEEDS, allowed, columns, combine, discover


INDEX = SEEDS["荣耀"][0]
OVERVIEW = INDEX + "honor-notebook-test/"
SPEC = OVERVIEW + "spec/"
GROUP = "10000000000001"
SHOP = f"https://www.honor.com/cn/shop/product/{GROUP}.html"
SKU = "11000000000002"
FAMILY = "荣耀测试本 Pro"
NAME = FAMILY + " 2027 16吋 U9 299HX Plus Windows 11 家庭中文版 RTX 5010 Ti 32GB 1TB 雪白"


def page(url, body):
    return BeautifulSoup(f'<link rel="canonical" href="{url}">{body}', "html.parser")


def card(group=GROUP, overview=OVERVIEW, family=FAMILY):
    return f"""<div class="product-series-text_area">
        <a href="{overview}"><h2 class="product-item_title">{family}</h2></a>
        <p data-ec-product-id="{group}"></p>
        <a data-ec-product-id="{group}" href="{SHOP}?cid=123">购买</a></div>"""


def spec(weight="雪白：约2.41kg\n玫红/银灰：约2.37kg", family=FAMILY, **changes):
    fields = {"机身重量":weight, "处理器型号":"Ultra 7 Processor 277HX\nUltra 9 Processor 299HX Plus",
              "显卡类型":"NVIDIA RTX 5010 Ti\nNVIDIA RTX 5010", "内存容量":"16GB\n32(16*2)GB",
              "硬盘类型":"1TB 固态硬盘", "屏幕尺寸":"16英寸", "屏幕类型":"IPS屏，LCD",
              "刷新率":"60Hz/240Hz", "亮度":"500尼特（峰值亮度）", "屏幕分辨率":"2560x1600像素",
              "电池":"90Wh", "接口":"雷电4 x 1 USB-C 10Gbps", **changes}
    cells = "".join(f"""<div class="products-spec-component-list-item-right-item-list-item">
          <h3>{label}</h3><div class="products-spec-component-list-item-desc-container">
          <div class="cc-product-content-container" data-class="p2" data-value="{escape(value)}"></div>
          <div class="cc-product-content-container" data-class="p4" data-value="续航测试 150尼特"></div>
          </div></div>""" for label, value in fields.items())
    colours = "".join(f'<img class="exterior" alt="{c}">' for c in ("雪白","玫红","银灰"))
    return page(SPEC, f"""<h1 class="product-name"><span data-productname="{family}">{family}</span></h1>
        <div class="product-specs-v2"><div class="products-spec-component-list">{colours}{cells}</div></div>
        <aside><h3>机身重量</h3><div data-value="约1kg">推荐机型</div></aside>""")


def store(sku=SKU, title=NAME, colour="雪白", config="U9|RTX5010 Ti|32GB|1TB", group=GROUP, extra=""):
    def attr(k, v):
        return f'ec.product.addSkuAttr("{sku}","1","{k}","2","{v}","1","1");'
    title = title.replace(" ", "&#x20;")
    return page(SHOP, f"""<h1>默认选中银灰 16GB，约2.37kg</h1><script>
      ec.product.id = "{group}"; ec.product.name = "{FAMILY}";
      {attr("颜色",colour)} {attr("配置",config)} {attr("套餐","官方标配")}
      ec.product.setSku("{SKU}", {{ code:"1", name:"{title}", type:"normal" }}); {extra}
    </script>""")


def test_link_origin_and_strict_model_paths():
    for brand, seeds in SEEDS.items():
        assert all(allowed(brand, url) for url in seeds)
    assert allowed("荣耀", SPEC) and allowed("荣耀", SHOP)
    assert not allowed("宏碁", SPEC)
    for url in (SPEC.replace("https:", "http:"), SPEC.replace(".com/", ".com.evil/"),
                SPEC.replace(".com/", ".com@evil/"), SPEC.replace(".com/", ".com:443/"),
                SPEC + "?tracking=1", SPEC + "#hero", SPEC + "\n", SPEC + "../spec/",
                SPEC.replace("honor-notebook", "honor-%2fnotebook"), SHOP + "?cid=2", None):
        assert not allowed("荣耀", url)
        assert not columns("荣耀", url, spec())
    doc = page(INDEX, card() + card() + '<a href="javascript:void(0)">荣耀</a>'
               '<a href="//evil.test/cn/laptops/honor-fake/">荣耀外链</a>')
    assert set(discover("荣耀", INDEX, doc)) == {(SPEC,FAMILY), (SHOP,FAMILY), (OVERVIEW,FAMILY)}
    assert not columns("荣耀", INDEX, doc)


def test_conditional_fields_and_multiple_choices_are_not_merged_into_skus():
    rows = columns("荣耀", SPEC, spec())
    assert len(rows) == 3 and all(r["family_only"] for r in rows)
    assert [r["variant"] for r in rows] == ["雪白","玫红","银灰"]
    assert rows[0]["weight"] == "雪白：约2.41kg"
    assert rows[1]["weight"] == rows[2]["weight"] == "玫红/银灰：约2.37kg"
    assert all("峰值亮度" in r["display"] and "150尼特" not in r["display"] for r in rows)
    assert all("60Hz/240Hz" in r["display"] and "IPS屏，LCD" in r["display"] for r in rows)
    assert "Ultra 7" in rows[0]["cpu"] and "Ultra 9" in rows[0]["cpu"]
    assert not columns("荣耀", SPEC + "other", spec())
    assert not columns("荣耀", SPEC, page(OVERVIEW, str(spec())))
    assert not columns("荣耀", SPEC, page(SPEC, "<h1>宣传页 1.2kg</h1>"))


@pytest.mark.parametrize("weight", ["银灰：重约2kg", "最低约1.9kg起", "不含电源：2kg", "雪白：2kg\n雪白：3kg"])
def test_unspecified_variant_never_assigns_weight(weight):
    row, = columns("荣耀", SPEC, spec(weight))
    assert not row["weight"] and not row.get("variant")


def test_store_sku_must_match_directory_spec_and_exact_finish():
    docs = {INDEX:page(INDEX, card()), SPEC:spec(), SHOP:store()}
    (source, shop, row), = combine("荣耀", docs)
    assert (source, shop) == (SPEC, SHOP)
    assert row["model"] == NAME and row["sku_id"] == SKU and row["family_only"]
    assert row["family"] == FAMILY + " 2027"
    assert row["cpu"] == "U9 299HX Plus" and row["gpu"] == "RTX 5010 Ti"
    assert row["variant"] == "雪白" and row["weight"] == "雪白：约2.41kg"
    assert row["memory"] == "32GB" and row["storage"] == "1TB"
    assert not columns("荣耀", SHOP, docs[SHOP])
    for url in docs:
        assert not combine("荣耀", {key:v for key,v in docs.items() if key != url})


def test_wrong_identity_changed_options_and_neighbour_skus_are_rejected():
    docs = {INDEX:page(INDEX, card()), SPEC:spec(), SHOP:store()}
    wrong = "12345678900000"
    for directory in (card(group=wrong), card(family=FAMILY+" Plus"),
                      card()+card(overview=INDEX+"honor-another/")):
        assert not combine("荣耀", {**docs, INDEX:page(INDEX, directory)})
    for other in (store(sku=wrong), store(group=wrong), store(title=NAME.replace("Pro","Pro Max")),
                  store(colour="银灰"), store(config="U9|RTX5010|32GB|1TB"),
                  store(title=NAME.replace(" Plus","")),
                  store(extra=f'ec.product.addSkuAttr("{SKU}","1","颜色","2","银灰","1","1");')):
        assert not combine("荣耀", {**docs, SHOP:other})
    for other in (spec(family=FAMILY+" Max"), spec(屏幕尺寸="14英寸"), spec(显卡类型="RTX 5010"),
                  spec(内存容量="16GB"), spec(机身重量="银灰：约2.4kg")):
        assert not combine("荣耀", {**docs, SPEC:other})


def test_store_confirms_only_the_colour_weight_after_unique_reverse_match():
    from datetime import datetime, timezone
    from scripts.oem_evidence import apply_columns

    now = datetime(2026,12,30,3,tzinfo=timezone.utc)
    stamp = "2026-12-30T02:40:00+00:00"
    docs = {INDEX:page(INDEX, card()), SPEC:spec(), SHOP:store()}
    (_, _, sold), = combine("荣耀", docs)
    col = dict(sold, brand="荣耀", url=SPEC, shop_url=SHOP, directory_url=INDEX,
               checked_at=stamp, shop_checked_at=stamp, directory_checked_at=stamp,
               sha256="a"*64, shop_sha256="b"*64, directory_sha256="c"*64, battery="90Wh")
    title = FAMILY + " 2027(U9 299HX Plus/32GB/1TB/RTX5010Ti/雪白)"
    item = dict(brand="荣耀", title=title, cpu="Ultra 9 299HX", gpu="RTX 5010 Ti", dedicated_gpu=True,
                memory_gb=32, storage_gb=1024, refresh_rate=240, screen_size=16, resolution="2560×1600",
                evidence={"cpu":"Ultra 9 299HX Plus","gpu":"NVIDIA RTX 5010 Ti"},
                weight_kg=2.41, battery_wh=90)
    result = {"items":[dict(item)]}
    assert apply_columns(result,[col],now)["sku"] == 1
    proof = result["items"][0]["manufacturer_evidence"]
    assert proof["weight_kg"]["status"] == "confirmed" and proof["weight_kg"]["sku_id"] == SKU
    assert proof["battery_wh"]["scope"] == "series"
    assert apply_columns(result,[],now)["sku"] == 1
    proof["weight_kg"]["shop_checked_at"] = "2026-01-01T00:00:00Z"
    assert not apply_columns(result,[],now).get("sku")
    for patch in (dict(shop_url=INDEX), dict(shop_sha256=""), dict(directory_url=SHOP),
                  dict(directory_checked_at="2026-06-01T00:00:00Z"), dict(shop_checked_at="2027-01-01T00:00:00Z"),
                  dict(variant="银灰"), dict(weight="银灰：约2.41kg"), dict(weight="约2.41kg"),
                  dict(sku_id=""), dict(display=col["display"].replace("240Hz","165Hz")),
                  dict(display=col["display"]+"\n1920×1080"),dict(model=NAME.replace("299HX","298HX"))):
        assert not apply_columns({"items":[dict(item)]},[dict(col, **patch)],now).get("sku")
    for patch in (dict(title=title.replace("雪白","银灰")), dict(title=title.replace("雪白","雪白/银灰")),
                  dict(title=title.replace(" Plus","")), dict(memory_gb=16), dict(refresh_rate=None),
                  dict(resolution="1920×1080"), dict(evidence={}), dict(gpu_conflict=True)):
        assert not apply_columns({"items":[dict(item,**patch)]},[col],now).get("sku")
    assert not apply_columns({"items":[dict(item),dict(item)]},[col],now).get("sku")
    assert not apply_columns({"items":[dict(item)]},[col,dict(col,sku_id=GROUP)],now).get("sku")


def test_acer_ignores_desktops_javascript_and_picture_only_specifications():
    url = SEEDS["宏碁"][0]
    doc = page(url, """<ul class="nav-fir"><li><a href="../category.html?parentid=324">游戏本</a>
       <ul class="nav-sec"><li><a href="../product_list.html?parentid=350">测试游戏本系列</a></li></ul></li>
       <li><a href="../category.html?parentid=351">游戏台机</a></li>
       <li><a href="javascript:getAscll(1000,'product_list_view.html')">游戏本</a></li></ul>""")
    assert discover("宏碁", url, doc) == [("https://www.acer.com.cn/product_list.html?parentid=350","测试游戏本系列")]
    assert not columns("宏碁", url, doc)
    for brand in ("机械革命", "神舟", "ThinkBook"):
        seed = SEEDS[brand][0]
        shell = page(seed, '<script>var title="笔记本";</script><img alt="重量：1kg">')
        assert not columns(brand, seed, shell) and not discover(brand, seed, shell)


def test_lenovo_requires_the_same_product_in_all_card_references():
    url = SEEDS["ThinkPad"][0]
    target = "https://mitem.lenovo.com.cn/product/1234567.html"
    name = "ThinkPad 示例 2027 英特尔工程师本"
    body = f"""<a href="{target}"><img gimage="1234567"><div class="content">
       <p class="title"><span class="product-name">{name}</span></p>
       <p class="config">Ultra 7 265H/Windows 11/16G+16G/1TB SSD/RTX 1100Ada/16英寸 400nit</p>
       <span gcode="1234567"></span></div></a>"""
    doc = page(url, body)
    assert discover("ThinkPad", url, doc) == [(target,name)]
    row, = columns("ThinkPad", url, doc)
    assert row["family_only"] and row["memory"] == "16G+16G" and row["gpu"] == "RTX 1100Ada"
    assert not row["weight"] and not row["battery"]
    assert not columns("ThinkBook", url, doc)
    assert not columns("ThinkPad", url, page(url, body.replace('gcode="1234567"', 'gcode="2234567"')))
    assert not columns("ThinkPad", url, page(url, body+body.replace("1100Ada","2200Ada")))


def test_hasee_only_bound_product_properties_no_mixed_carousel():
    url="https://www.hasee.com/goods/detail/1001"
    base=SEEDS["神舟"][0]
    assert discover("神舟",base,page(base,f'<a href="{url}">战神测试本</a>'))==[(url,"战神测试本")]
    data={"@type":"Product","sku":"TEST-123","name":"神舟战神测试","brand":{"name":"神舟"},"url":url,
          "additionalProperty":[dict(name=k,value=v,**{"@type":"PropertyValue"})
               for k,v in {"处理器":"i7 12700H","显卡":"RTX4060","内存":"32GB","硬盘":"1TB",
                           "屏幕":"16英寸 2560x1600 165Hz","机身重量":"2.68kg"}.items()]}
    def node(obj):
        return '<script type="application/ld+json">'+json.dumps(obj)+'</script>'
    assert columns("神舟",url,page(url,node(data)))[0]["weight"]=="2.68kg"
    assert not columns("神舟",url,page(url,node(data)*2))
    assert not columns("神舟",url,page(url,node(dict(data,brand="其他品牌"))))
    assert not columns("神舟",url,page(url,node(dict(data,url=base))))
    assert not columns("神舟",url,page(url,node(dict(data,hasVariant=["X"]))))
