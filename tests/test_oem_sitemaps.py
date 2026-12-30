"""Offline sitemap transport and parser limits."""
import time
from xml.parsers import expat
import pytest
import requests

from scripts import oem_sitemaps as maps
from scripts.oem_storefronts import HP, MR

A = "https://www.honor.com/cn/laptops/honor-magicbook-16-2027/"
B = MR+"products/yao-shi-16-ultra"
C = HP+"hp-test-16-inch-gaming-laptop-xy1234tx-abc12pa.html"


def xml(*links,index=False):
    name,field = ("sitemapindex","sitemap") if index else ("urlset","url")
    return (f'<{name} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<{field}><loc>{u}</loc></{field}>" for u in links)+f"</{name}>").encode()


def test_only_product_pages_on_the_same_site():
    raw = xml(A,A+"spec/",B,A.replace(".com/",".com.fake/"),A+"?cid=123",A+"%2f",
              A+"../",A.replace("https:","http:"),A.replace("www.","me@www."),A+"#tag",
              "https://www.honor.com/cn/shop/product/10000000000001.html")
    assert maps.locations([raw[:25],raw[25:]],"荣耀")==[A+"spec/"]
    assert maps.locations([xml(B+"/",B+"/downloads/",MR+"products/iminipro365",MR)],"机械革命")==[B]
    assert maps.locations([xml(C,HP+"hp-office-printer-abc12pa.html",HP+"sitemap.xml")],"惠普")==[C]
    assert not maps.product("华硕","https://www.asus.com.cn/laptops/for-home/all-series/")


def test_strict_xml_size_and_index_depth(monkeypatch):
    part=HP+"sitemap-1-2.xml"
    data=xml(part,part,HP+"sitemap-1-9999.xml",HP+"nested.xml",part+"?q=1",A,index=True)
    assert maps.locations([data],"惠普",True)==[part]
    for bad in (data,xml(A)[:-6],b'<html/>',
                b'<!DOCTYPE urlset [<!ENTITY x "a">]><urlset/>',
                b'<!DOCTYPE urlset SYSTEM "https://invalid.test/external"><urlset/>',
                b'<urlset><url><loc><b>bad</b></loc></url></urlset>'):
        with pytest.raises((ValueError,expat.ExpatError)):
            maps.locations([bad],"荣耀")
    monkeypatch.setattr(maps,"MAX_BYTES",len(xml(A))-1)
    with pytest.raises(ValueError):
        maps.locations([xml(A)],"荣耀")


class Maps:
    def __init__(self, payload):
        self.calls=[]
        self.payload=payload

    def get(self,url,**kw):
        self.calls.append(url)
        assert not kw["allow_redirects"] and kw["stream"]
        r=requests.Response()
        r.url=url
        r.status_code,r._content=self.payload[url]
        r.headers["Content-Type"]="text/xml; charset=utf-8"
        r._content_consumed=True
        return r


def test_only_announced_partitions_share_host_refusal_and_time_budget():
    one,two=HP+"sitemap-1-1.xml",HP+"sitemap-1-2.xml"
    hp=maps.ROOTS["惠普"]
    session=Maps({hp:(200,xml(one,two,index=True)),one:(429,b""),two:(200,xml(C))})
    refused=set()
    live=[]
    run=lambda:maps.discover(["惠普"],session,time.monotonic()+250,lambda:live.append(1),refused,0)
    links,stats=run()
    assert not links and stats==dict(map_requests=2,maps_read=1,map_links=0)
    assert session.calls==[hp,one] and refused=={"www.hpstore.cn"} and len(live)==2
    run()
    assert len(session.calls)==2
    refused.clear()
    session.payload[one]=(200,xml(C))
    assert run()[0]=={C:"惠普"}
    assert not maps.discover(["惠普"],session,time.monotonic()+5,lambda:None,set(),0)[0]
