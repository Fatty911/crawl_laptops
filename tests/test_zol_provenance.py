from copy import deepcopy

import pytest

from scripts import merge_data as merge, zol_provenance as proof
from scripts.catalog_quality import collect_reports

STAMP = "2026-08-10T01:02:03+00:00"


def native(n=1234, pixels="2560x1600"):
    text = "全尺寸键盘(包含独立数字键盘)，背光键盘"
    return dict(source_product_id=str(n), title="测试工作站 (i7-13700H/32GB/1TB/RTX4060)",
                source_url=f"https://detail.zol.com.cn/notebook/index{n}.shtml",
                spec_url=f"https://detail.zol.com.cn/{(n+999)//1000}/{n}/param.shtml",
                source="ZOL", atomic_source_names=["ZOL"], fetched_at=STAMP, source_rank=41,
                memory_gb=32, storage_gb=1024, resolution=pixels, cpu="i7-13700H", gpu="RTX4060",
                screen_size=16, dedicated_gpu=True, keyboard_backlight=True, numeric_keypad=True,
                evidence=dict(gpu="独立显卡 RTX4060", keyboard_backlight=text, numeric_keypad=text))


def published():
    row = native()
    item = dict(deepcopy(row), source_urls={"ZOL": row["source_url"]}, source_ranks={"ZOL":41}, source_count=1)
    collect_reports(item, [deepcopy(row)])
    return item


def test_matching_archive_rechecks_keyboard_before_eligibility(monkeypatch):
    row, other = native(), native(2345)
    row["numeric_keypad"] = None
    row["evidence"]["numeric_keypad"] = row["evidence"]["keyboard_backlight"] = "背光键盘"
    monkeypatch.setattr(merge, "checkpoint", lambda: {row["source_url"]:row})
    data = {"items":[published(),dict(other,source_urls={"ZOL":other["source_url"]})], "aws":{"kind":"increment"}}
    old = deepcopy(data)
    result, rejected = merge.revalidate_payload(data)
    assert data == old and len(rejected) == 1
    assert rejected[0]["reasons"] == ["numeric_keypad_not_confirmed"]
    assert rejected[0]["native_recheck"]["sha256"] == proof.HISTORY_SHA
    assert result["count"] == 1 and result["items"][0]["source_url"] == other["source_url"]
    with pytest.raises(ValueError, match="digest"):
        proof.index_snapshot(b"unverified")


def test_only_orphan_link_with_independent_screen_disagreement_can_move():
    row, peer = native(), native(2345,"1920x1200")
    lookup = {i["source_url"]:i for i in (row,peer)}
    item = published()
    item["source_urls"]["ZOL"] = peer["source_url"]
    for patch in ({"historical_price":9999},{"price_checked_at":STAMP},{"price":1111},{"fetched_at":"2026-12-01T00:00:00Z"},{"offers":[{"url":peer["source_url"]}]},
                  {"title":"另一配置"},{"source_product_id":"999"},{"memory_gb":64},{"spec_url":peer["spec_url"]}):
        candidate = dict(deepcopy(item), **patch)
        assert not proof.repair_observation(candidate, lookup, True)
    assert not proof.repair_observation(item, lookup, False)
    assert proof.repair_observation(item, lookup, True) == ["source_url"]
    assert item["source_urls"]["ZOL"] == row["source_url"]
    assert not proof.repair_observation(item, lookup, True)


@pytest.mark.parametrize("missing", [False,True])
def test_unresolved_old_link_cannot_grant_a_borrowed_keyboard(missing):
    row, item = native(), published()
    row["numeric_keypad"] = None
    row["evidence"]["numeric_keypad"] = "背光键盘"
    item["source_urls"]["ZOL"] = "https://detail.zol.com.cn/notebook/index98765.shtml"
    item["price"] = 1000
    if missing:
        item["field_evidence"].pop("numeric_keypad")
    else:
        item["field_evidence"]["numeric_keypad"][0]["source"] = "历史合并记录"
    assert proof.repair_observation(item, {row["source_url"]:row}, False)==["numeric_keypad"]
    assert "numeric_keypad_not_confirmed" in merge.meets_publish_requirements(merge.recheck_keyboard(item))[1]


@pytest.mark.parametrize("field_source", ["ZOL","历史合并记录","PConline","unowned"])
def test_old_url_report_or_false_source_cannot_rescue_borrowed_keypad(field_source):
    row,item=native(),published()
    row["numeric_keypad"]=None
    row["evidence"]["numeric_keypad"]="背光键盘"
    old="https://detail.zol.com.cn/notebook/index9999.shtml"
    item["source_urls"]["ZOL"]=old
    item["field_evidence"]["numeric_keypad"][0].update(url=old, source=field_source)
    assert proof.repair_observation(item,{row["source_url"]:row},True)==["numeric_keypad"]
    assert item["numeric_keypad"] is None and item["field_evidence"]["numeric_keypad"]==[]
    assert item["superseded_keyboard_reports"]["numeric_keypad"][0]["url"] == old
    assert not merge.meets_publish_requirements(merge.recheck_keyboard(item))[0]


@pytest.mark.parametrize("patch,expected", [
    ({"checked_at":"2026-09-01T02:00:00Z"},True),
    ({"checked_at":STAMP},False),({"checked_at":"not-a-date"},False),
    ({"checked_at":"2026-09-01T02:00:00Z","raw":""},False),
    ({"checked_at":"2026-09-01T02:00:00Z","raw":"数字小键盘选配"},False),
])
def test_only_bound_newer_explicit_primary_proof_survives(patch,expected):
    row,item=native(),published()
    row["numeric_keypad"]=None
    row["evidence"]["numeric_keypad"]="背光键盘"
    item["field_evidence"]["numeric_keypad"][0].update(patch)
    proof.repair_observation(item,{row["source_url"]:row},True)
    assert (item["numeric_keypad"] is True) is expected


def test_missing_evidence_container_does_not_grant_an_unwitnessed_positive():
    row, item = native(), published()
    del item["evidence"],item["field_evidence"]
    row["numeric_keypad"] = None
    row["evidence"]["numeric_keypad"] = "背光键盘"
    proof.repair_observation(item,{row["source_url"]:row},False)
    assert item["numeric_keypad"] is None
    assert not merge.meets_publish_requirements(merge.recheck_keyboard(item))[0]


def test_unmatched_archive_and_wrong_url_fail_closed():
    row,item=native(),published()
    for archive in ({}, {row["source_url"]:dict(row, memory_gb=16)}):
        wrong=deepcopy(item)
        wrong["source_urls"]["ZOL"]="https://detail.zol.com.cn/notebook/index98765.shtml"
        wrong["field_evidence"]["numeric_keypad"][0]["url"]=wrong["source_urls"]["ZOL"]
        proof.repair_observation(wrong,archive,False)
        assert not merge.meets_publish_requirements(merge.recheck_keyboard(wrong))[0]


def test_production_archive_cannot_be_skipped_or_forged(monkeypatch):
    item=published()
    item["checkpoint"]=proof.HISTORY
    data={"items":[item],"aws":{"kind":"increment"}}
    monkeypatch.setattr(merge,"checkpoint",lambda:{})
    with pytest.raises(ValueError,match="verified ZOL"):
        merge.revalidate_payload(data)
    with pytest.raises(ValueError,match="digest"):
        merge.revalidate_payload(data,archive_bytes=b"unverified")


def test_archive_replaces_only_contaminated_aggregate_gpu_readings():
    row, item = native(), published()
    item.update(gpu_conflict=True, dedicated_gpu=None, dedicated_gpu_state="conflict")
    item["evidence"]["gpu"] = "独立显卡 RTX4070"
    for key, value in (("gpu","RTX4070"), ("dedicated_gpu","conflict")):
        item["field_evidence"][key] = [{"source":"历史合并记录","value":value,
                                       "url":row["source_url"],"checked_at":STAMP}]
    live = deepcopy(item)
    live["field_evidence"]["gpu"][0]["source"] = "ZOL"
    index = {row["source_url"]:row}
    assert not proof.repair_observation(live, index, False)
    assert proof.repair_observation(item, index, False) == ["gpu"]
    assert not item["gpu_conflict"] and item["dedicated_gpu"] is True
    assert item["superseded_gpu_reports"]["gpu"][0]["value"] == "RTX4070"


def test_merge_does_not_attach_neighbour_detail_or_edition():
    a, b = native(), native(2345)
    a["extra"] = "primary"
    a["evidence"].pop("gpu")
    b["evidence"]["gpu"] = "other's evidence"
    assert "gpu" not in merge.merge_group([a,b])["evidence"]
    x,y = (dict(a, cpu=cpu, title=cpu) for cpu in ("Ultra 9 290HX","Ultra 9 290HX Plus"))
    assert not merge.compatible_sku(x,y)
