"""Offline evidence audit, independent of any one published catalogue or SKU."""
from copy import deepcopy
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from hashlib import sha256

import pytest

from scripts import audit_catalog_coverage as coverage


NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)
ZOL = "https://detail.zol.com.cn/notebook/index123.shtml"
PC = "https://product.pconline.com.cn/notebook/asus/789.html"
DEFAULTS = dict(hide_dedicated_gpu=True, memory_min_gb=24, storage_min_gb=1024, brightness_min_nits=350)


def sample(n=123, **kwargs):
    url = ZOL.replace("123", str(n))
    return dict(dict(source_url=url, source_product_id=str(n), source="ZOL", atomic_source_names=["ZOL"],
                     source_urls={"ZOL":url}, title="样机专业版 16英寸", identity_key="same-family",
                     cpu="Intel Core i7-13620H", numeric_keypad=True, keyboard_backlight=True,
                     memory_gb=32, storage_gb=1024, screen_size=16, dedicated_gpu=False,
                     brand="华硕", brightness=None, field_evidence={}, conflicts={}), **kwargs)


def official(**changes):
    fields = ("brand", "title", "source_url", "cpu", "gpu", "dedicated_gpu", "memory_gb",
              "storage_gb", "screen_size", "resolution", "refresh_rate")
    binding=sha256(json.dumps([sample().get(k) for k in fields],ensure_ascii=False).encode()).hexdigest()
    return dict(dict(binding=binding,status="confirmed", value=2.35, model="样机专业版", scope="sku", raw="整机重量 2.35 kg",
                     checked_at=NOW.isoformat(), sha256="a"*64, url="https://www.asus.com.cn/laptops/testing/"),
                **changes)


def test_listing_coverage_is_independent_of_dated_report_count():
    zol = dict(source="ZOL", url=ZOL, value=2.35, checked_at=NOW.isoformat())
    pc = dict(source="PConline", url=PC, value=2.25, checked_at=NOW.isoformat())
    old = dict(zol, source="历史合并记录")
    reports = dict(weight_kg=[zol, zol, old, pc], memory_gb=[zol, old, dict(pc, checked_at=None)],
                   screen_type=[old], ports=[dict(zol, url=PC)], dedicated_gpu=[dict(zol, value=False)])
    row = sample(source_urls={"ZOL":ZOL, "PConline":PC}, atomic_source_names=["ZOL", "PConline", "ZOL"],
                 field_evidence=reports, conflicts={"weight_kg":"重量不同", "gpu":"异配", "dedicated_gpu":"异配"},
                 conflict_kinds={"weight_kg":"cross_source", "gpu":"within_source", "dedicated_gpu":"within_source"},
                 comparison_notes={"color_gamut":"格式不同"}, gpu_conflict=True,
                 manufacturer_evidence={"weight_kg": official(), "brightness": official(scope="series")})
    payload = {"items":[row, sample(234)]}
    original = deepcopy(payload)
    summary, _ = coverage.inventory(payload, NOW, DEFAULTS)
    stats, fields = summary["all"], summary["fields"]
    assert stats["single"] == stats["multi"] == stats["exact"] == stats["series"] == 1
    assert stats["verified"] == 0 and stats["cross_source"] == stats["within_source"] == 1
    assert stats["issues"] == 2 and stats["conflict_keys"] == 3 and stats["explained"] == 1
    assert summary["default"]["single"] == summary["default"]["skus"] == 1
    assert fields["weight_kg"]["multi"] == fields["memory_gb"]["single"] == fields["ports"]["other"] == 1
    assert fields["screen_type"]["historical"] == 1
    assert fields["dedicated_gpu"]["missing"] == 0 and fields["brightness"]["missing"] == 2
    assert sum(summary["field_sources"].values()) == 2 * len(coverage.FIELDS)
    assert payload == original


def test_scoped_manufacturer_and_default_filters():
    for patch, state in [
        ({"scope":"series"}, "family_only"), ({"status":"ambiguous"}, "ambiguous"),
        ({"status":"disagrees"}, "disagrees"), ({"value":None}, "invalid"),
        ({"checked_at":(NOW-timedelta(days=90)).isoformat()}, "confirmed"),
        ({"checked_at":(NOW-timedelta(days=91)).isoformat()}, "expired"),
        ({"checked_at":(NOW+timedelta(seconds=1)).isoformat()}, "invalid"),
        ({"url":"https://www.asus.com.cn.evil.invalid/laptops/"}, "invalid"), ({"sha256":"x"}, "invalid")]:
        assert coverage.maker_status(official(**patch), "华硕", NOW, sample()) == state
    for patch in (dict(binding=None),dict(sha256=int("1"*64))):
        assert coverage.maker_status(official(**patch), "华硕", NOW, sample())=="invalid"
    assert coverage.maker_status(official(), "神舟", NOW, sample(brand="神舟")) == "invalid"
    assert coverage.maker_status(official(binding="f"*64), "华硕", NOW, sample()) == "invalid"
    assert coverage.visible(sample(brightness="未知"), DEFAULTS)
    assert not coverage.visible(sample(brightness="349 nit"), DEFAULTS)
    assert not coverage.visible(sample(dedicated_gpu_state="optional"), DEFAULTS)
    price = dict(price=3500, kind="reference", checked_at=(NOW-timedelta(days=30)).isoformat())
    assert coverage.recent(dict(offers=[price]), NOW)
    assert not coverage.recent(dict(offers=[dict(price, kind="historical")]), NOW)


def test_trace_requires_https_and_a_nonroot_manufacturer_path():
    insecure = PC.replace("https:", "http:")
    row=sample(source_urls={"ZOL":ZOL, "PConline":insecure}, atomic_source_names=["ZOL","PConline"],
               field_evidence={"weight_kg":[dict(source="PConline",value=2.3,url=insecure,checked_at=NOW.isoformat())]})
    stats,fields,_,_,urls = coverage.analyze(row,NOW)
    assert stats["single"] and urls=={"ZOL":ZOL} and not fields["weight_kg"]["bound"]
    for path in ("/","//","/./","/laptops/../"):
        assert coverage.maker_status(official(url="https://www.asus.com.cn"+path),"华硕",NOW,sample())=="invalid"
    assert not coverage.observation_time("2026-12-29 02:34:56+00:00")
    rog=sample(brand="ROG")
    from scripts.oem_evidence import _identity
    assert coverage.maker_status(official(binding=_identity(rog)), "ROG", NOW, rog)=="confirmed"


def test_sensitive_paths_and_free_text_are_never_public():
    slug = "ghp_" + "x"*28
    for path in ("/token=HIDDEN/laptops", "/a\x01b", "/a\n", "/a?sessionid=HIDDEN", "/session/HIDDEN",
                 "/a/%2574oken", "/"+slug+"/specs", "/a#HIDDEN", "/a/AKIA"+"X"*16):
        url = "https://www.asus.com.cn" + path
        assert not coverage.public_url(url)
        assert coverage.maker_status(official(url=url), "华硕", NOW, sample()) == "invalid"
    assert not coverage.product(PC.replace("asus", slug))
    for raw in (slug, "sessionid=HIDDEN", "%2567"+slug[1:], "session%3Did"):
        assert coverage.text(raw) == "已隐藏"
    assert coverage.text("100% DCI-P3") == "100% DCI-P3"
    acer = "https://www.acer.com.cn/product.html?productid=123abc"
    assert coverage.public_url(acer) == acer
    assert not coverage.public_url(acer+"&sid=HIDDEN")


def test_reject_leaked_brand_counts_and_readable_output_folder(tmp_path):
    raw = {"items":[sample()], "pipeline":{"manufacturer":{"brands":{"华硕":{
        "pages":"password=HIDDEN","columns":"https://invalid.test/?token=HIDDEN"}}}}}
    source=tmp_path/"input.json"
    source.write_text(json.dumps(raw),encoding="utf8")
    if os.name=="posix":
        folder=tmp_path/"unsafe"
        folder.mkdir()
        folder.chmod(0o755)
        with pytest.raises(ValueError,match="private"):
            coverage.audit(source,folder)
    folder=tmp_path/"private"
    coverage.audit(source,folder)
    assert "HIDDEN" not in (folder/"brands.csv").read_text(encoding="utf-8-sig")


def test_no_field_or_source_credentials_no_formula_and_no_docs_export(tmp_path):
    source = tmp_path/"latest.json"
    raw = dict(source="ZOL", url=ZOL+"?token=HIDDEN", raw="=42", value=42)
    data = {"items":[sample(brand="＠Example", title=" \ufeff=2+2", conflicts={"configuration":"错配"},
                            field_evidence={"brightness":[raw]},
                            manufacturer_evidence={"cpu":official(url="https://abc:HIDDEN@www.asus.com.cn/")})]}
    source.write_text(json.dumps(data), encoding="utf8")
    before = source.read_bytes()
    directory = tmp_path/"private"
    coverage.audit(source, directory)
    assert source.read_bytes() == before
    for name, n in [("fields",len(coverage.FIELDS)+1), ("skus",1), ("brands",1)]:
        path = directory/(name+".csv")
        assert path.read_bytes().startswith(b"\xef\xbb\xbf")
        assert "HIDDEN" not in path.read_text(encoding="utf-8-sig")
        with path.open(encoding="utf-8-sig", newline="") as f:
            header, *rows = csv.reader(f)
        assert len(rows) == n and all(len(row) == len(header) for row in rows)
        assert rows[0][0].startswith("'")
        if name == "fields":
            assert next(row for row in rows if row[3] == "brightness")[header.index("来源原文")] == "'=42"
    assert "HIDDEN" not in (directory/"summary.json").read_text(encoding="utf8")
    with pytest.raises(FileExistsError):
        coverage.audit(source, directory)
    with pytest.raises(ValueError, match="outside docs"):
        coverage.audit(source, tmp_path/"docs"/"report")
    assert not (tmp_path/"docs").exists()


def test_baseline_changes_require_release_and_replay_evidence(tmp_path):
    first = sample()
    withdrawn = sample(234, numeric_keypad=False)
    base, current = tmp_path/"old.json", tmp_path/"latest.json"
    base.write_text(json.dumps({"items":[first,withdrawn]}), encoding="utf8")
    payload = {"items":[dict(first, brightness=350), sample(345)]}
    current.write_text(json.dumps(payload), encoding="utf8")
    before = base.read_bytes()
    report = coverage.audit(current, tmp_path/"initial", base)
    assert not report["changes"]["quarantined"]
    assert report["changes"]["removed_unconfirmed"] == [withdrawn["source_url"]]
    assert report["changes"]["baseline_replay_only"][0]["absent"] is True
    payload["pipeline"] = {"baseline_recheck":{"examined":2,"eligible":1,"quarantined":1}}
    current.write_text(json.dumps(payload), encoding="utf8")
    fixed = coverage.audit(current, tmp_path/"verified", base)
    assert fixed["changes"]["quarantined"][0]["source_url"] == withdrawn["source_url"]
    assert fixed["changes"]["quarantined"][0]["reasons"] == ["numeric_keypad_not_confirmed"]
    assert fixed["changes"]["added"] == [sample(345)["source_url"]]
    for key,invalid in (("quarantined",True),("eligible",1.0),("examined",2.0)):
        test=deepcopy(payload)
        test["pipeline"]["baseline_recheck"][key]=invalid
        current.write_text(json.dumps(test),encoding="utf8")
        bad=coverage.audit(current,tmp_path/key,base)
        assert not bad["changes"]["baseline_recheck_matches"]
        assert bad["changes"]["quarantined"]==[]
    assert "brightness" in fixed["changes"]["changed"][ZOL]
    assert base.read_bytes() == before
    with pytest.raises(ValueError, match="ambiguous"):
        coverage.sku_index({"items":[first, first]})
