"""Private supplement exchange and global request budget."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import time

import pytest
import requests

from scripts import oem_refresh as bridge, oem_collect as crawler, oem_documents as docs
from scripts.aws_batch import digest, ENCODING

REV="a"*40
SHA="b"*64
BASE="cnb-data-original"
DAY="20261229"


class GitHub:
    def __init__(self):
        self.entries=[]
        self.blob=None

    def request(self, method, path, body=None):
        if path=="/commits/main":
            return {"sha":REV}
        if method=="GET" and path.startswith("/releases?"):
            return self.entries
        if method=="POST" and path=="/releases":
            assert body["draft"] and body["make_latest"]=="false"
            self.entries.append(dict(body,id=42,assets=[]))
        return self.entries[0]

    def assets(self,entry):
        return entry["assets"]

    def upload(self,entry,name,path):
        self.blob=path.read_bytes()
        entry["assets"].append(dict(state="uploaded",name=name,size=len(self.blob),
                                    digest="sha256:"+digest(self.blob)))


def test_supplement_reuses_private_draft_and_cannot_switch_release(tmp_path,monkeypatch):
    client=GitHub()
    doc=docs.packet("https://www.honor.com/cn/laptops/",b"<title>catalogue</title>","2026-12-29T01:00:00Z")
    body=dict(schema=1,producer=REV,period=DAY,baseline=BASE,baseline_sha256=SHA,pages=[doc])
    path=tmp_path/"source.json"
    path.write_bytes(json.dumps(body,**ENCODING).encode())
    ref=bridge.upload(client,path)
    assert ref==bridge.upload(client,path) and len(client.entries)==1
    for k,v in ref.items():
        monkeypatch.setenv(k,v)
    def fetch(api,draft,files,folder):
        assert files==[bridge.FILE]
        (folder/bridge.FILE).write_bytes(api.blob)
    monkeypatch.setattr(bridge,"download_assets",fetch)
    assert bridge.receive(client,tmp_path,BASE,SHA)==body
    for label,planned in (("another",SHA),(BASE,"c"*64)):
        with pytest.raises(ValueError):
            bridge.receive(client,tmp_path,label,planned)
    for patch in ({"draft":False},{"target_commitish":"wrong"},{"tag_name":"fake"},{"assets":[]}):
        saved=deepcopy(client.entries[0])
        client.entries[0].update(patch)
        with pytest.raises(ValueError):
            bridge.receive(client,tmp_path,BASE,SHA)
        client.entries[0]=saved
    client.blob+=b"x"
    with pytest.raises(ValueError,match="digest"):
        bridge.receive(client,tmp_path,BASE,SHA)


def test_only_replay_the_published_packet_with_its_original_source_digest(tmp_path, monkeypatch):
    client = GitHub()
    doc = docs.packet("https://www.honor.com/cn/laptops/", b"<title>catalogue</title>", "2026-12-29T01:00:00Z")
    body = dict(schema=1, producer=REV, period=DAY, baseline=BASE, baseline_sha256=SHA, pages=[doc])
    src = tmp_path/"original.json"
    src.write_bytes(json.dumps(body, **ENCODING).encode())
    ref = bridge.upload(client, src)
    audit = dict(digest=ref["AWS_OEM_SHA256"], pages=1, period=DAY)
    def published(**updates):
        return json.dumps({"pipeline":{"manufacturer":dict(audit, **updates), "reprocessed_from":BASE}}).encode()
    def load(blob, planned=None):
        return bridge.receive(client, tmp_path, "cnb-data-later", planned or digest(blob), published=blob)
    source = dict(tag_name=BASE, draft=False, assets=[
        dict(name=n,state="uploaded",size=100,digest="sha256:"+SHA)
        for n in ("manifest.json","verified-site.zip","laptops-latest.json")])
    monkeypatch.setattr(client, "get_release", lambda tag:source if tag==BASE else None, raising=False)
    monkeypatch.setattr(bridge, "download_assets",
                        lambda api,draft,files,folder:(folder/bridge.FILE).write_bytes(api.blob))
    monkeypatch.setattr(bridge, "unpack", lambda b,p,v:docs.unpack(
        b,p,v,datetime(2026,12,30,tzinfo=timezone.utc)))
    monkeypatch.setenv("AWS_OEM_REPLAY_ID", ref["AWS_OEM_ID"])
    assert load(published()) == body
    assert load(published(source_release=BASE)) == body
    for blob in (published(pages=2), published(period="20261228"), published(digest="c"*64),
                 published(source_release="cnb-data-other")):
        with pytest.raises(ValueError):
            load(blob)
    with pytest.raises(ValueError):
        load(published(), "d"*64)
    source["assets"][-1]["digest"] = "sha256:"+"e"*64
    with pytest.raises(ValueError):
        load(published())
    source["assets"][-1]["digest"] = "sha256:"+SHA
    client.entries[0]["target_commitish"] = "c"*40
    with pytest.raises(ValueError):
        load(published())
    client.entries[0]["target_commitish"] = REV
    with pytest.raises(ValueError):
        bridge.receive(client,tmp_path,BASE,SHA)
    monkeypatch.setenv("AWS_OEM_ID",ref["AWS_OEM_ID"])
    with pytest.raises(ValueError):
        load(published())


def test_global_page_limit_distinct_brand_origins_no_redirect_reuse(monkeypatch):
    pages=[]
    class Response(requests.Response):
        def __init__(self,url):
            super().__init__()
            self.url=url
            self.headers["Content-Type"]="text/html"
            self.status_code=200
            self._content=b"<title>catalogue</title>"
            self._content_consumed=True
    class Session:
        def get(self,url,**kwargs):
            assert kwargs["allow_redirects"] is False and kwargs["headers"]["Referer"].startswith("https://")
            pages.append(url)
            return Response(url)
    rows=[dict(brand=brand,title=brand+"天选测试",source_count=1,cpu="i7 14650HX",screen_size=screen)
          for brand in crawler.SEEDS for screen in range(14,19)]
    monkeypatch.setattr(crawler,"utc_now",lambda:"2026-12-29T02:04:00Z")
    bundle=crawler.collect_documents(rows,Session(),time.monotonic()+500,DAY,REV,lambda:2)
    assert len(bundle["pages"])==len(set(pages))==len(pages)==docs.LIMIT
    assert all(any(crawler.allowed(brand,u) for u in pages) for brand in crawler.SEEDS)
    observed=datetime(2026,12,29,3,tzinfo=timezone.utc)
    assert len(list(docs.unpack(bundle,DAY,REV,observed)))==docs.LIMIT
    with pytest.raises(ValueError):
        list(docs.unpack(dict(bundle,pages=bundle["pages"]+[bundle["pages"][0]]),DAY,REV,observed))
