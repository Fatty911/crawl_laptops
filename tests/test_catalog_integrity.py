"""Regression fixtures for catalogue admission, legacy evidence and SKU matching."""
from itertools import permutations

from scripts.crawl_keyboard_facts import merge_duplicate_facts, parse_keyboard
from scripts.catalog_quality import gpu_model
from scripts.gap_evidence import native_detail, same_configuration
from scripts.merge_data import (
    apply_keyboard_facts, build_identity_key, compatible_sku, keyboard_fact_for,
    merge_records, revalidate_payload,
)
from scripts.verify_publish_superset import missing_configurations


def laptop(**patch):
    return dict({
        "brand": "联想", "title": "联想星河16+ 2025", "cpu": "i7-14650HX",
        "source": "ZOL", "source_url": "https://detail.zol.com.cn/notebook/index20.shtml",
        "fetched_at": "2026-12-12T00:00:00Z", "numeric_keypad": True,
        "keyboard_backlight": True, "screen_size": 16, "refresh_rate": 165,
        "resolution": "2560×1600", "gpu": "AMD Radeon 780M", "dedicated_gpu": False,
        "memory_gb": 32, "storage_gb": 1024,
        "evidence": {"numeric_keypad": "独立数字键盘", "keyboard_backlight": "背光键盘"},
    }, **patch)


def fact(**patch):
    return dict({
        "source": "hp-official", "series": "战66", "size_inch": "16英寸",
        "model": "惠普战66 八代 16英寸", "page_url": "https://www.hpstore.cn/test-16.html",
        "keyboard_text": "防泼溅数字键盘", "numeric_keypad": True, "keyboard_backlight": True,
    }, **patch)


def test_official_readings_do_not_cross_models_or_features():
    for title in ("惠普战X 八代16英寸", "联想战66 八代16英寸", "惠普战66 九代16英寸",
                  "惠普战66 八代14英寸", "惠普战66 Pro 八代16英寸"):
        assert keyboard_fact_for(title, [fact()]) is None
    title = "惠普战66 八代16英寸"
    assert keyboard_fact_for(title, [fact(page_url="https://www.hpstore.cn.example/test.html")]) is None
    second = fact(page_url="https://www.hpstore.cn/test-16plus.html", keyboard_text="背光键盘")
    assert keyboard_fact_for(title, merge_duplicate_facts([fact(), second])) is None
    result = apply_keyboard_facts({"title": title}, [fact()])
    assert result["numeric_keypad"] and not result.get("keyboard_backlight")
    assert parse_keyboard("无数字小键盘、选配背光键盘") == {
        "numeric_keypad": False, "keyboard_backlight": None,
        "keyboard_states": {"numeric_keypad": "no", "keyboard_backlight": "optional"}}


def test_release_recheck_does_not_grandfather_false_facts_or_confident_gpu():
    good = laptop(title="联想星河16 2025 (RTX4050)", ports=["1×USB4", "1×HDMI2.1"])
    old = laptop(title="惠普战X 16酷睿版", brand="惠普", keyboard_fact_sources=["hp-official"],
                 evidence={"numeric_keypad_fact_url": fact()["page_url"],
                           "numeric_keypad_fact": "防泼溅数字键盘", "keyboard_backlight": "背光键盘"})
    released, rejected = revalidate_payload({"count": 2, "items": [old, good]})
    assert released["count"] == 1
    row = released["items"][0]
    assert row["gpu_conflict"] and row["dedicated_gpu"] is None
    assert row["usb4"] and row["video_output"]
    assert rejected[0]["reasons"] == ["numeric_keypad_not_confirmed"]
    assert revalidate_payload(released) == (released, [])
    assert old["numeric_keypad"] is True and good["dedicated_gpu"] is False


def test_parenthesized_editions_cannot_inherit_the_base_keypad():
    for variant in ("Pro", "Ultra", "Air", "Max", "Plus", "Neo"):
        for title in (f"惠普战66 八代（{variant}）16英寸", f"惠普战66 八代16英寸 ({variant})"):
            assert keyboard_fact_for(title, [fact()]) is None


def test_sibling_skus_on_the_same_url_survive_a_refresh():
    from scripts.preserve_publish_baseline import preserve
    a = laptop()
    b = dict(a, memory_gb=64, refresh_rate=240)
    old = {"items": merge_records([a, b])[0]}
    new = {"items": merge_records([dict(a, price=5100)])[0]}
    preserved = preserve(new, old)
    assert sorted(row["memory_gb"] for row in preserved["items"]) == [32, 64]
    assert not missing_configurations(old, preserved)


def test_stale_official_flags_and_coordinated_options_do_not_survive_replay():
    good = laptop()
    stale = laptop(screen_size=14, official_verified=True, keyboard_fact_sources=[])
    optional = laptop(evidence={field: "数字小键盘和背光均为选配"
                                for field in ("numeric_keypad", "keyboard_backlight")})
    for invalid in [stale, optional]:
        assert not merge_records([invalid])[0]
        released, rejected = revalidate_payload({"items": [invalid, good]})
        assert len(rejected) == 1 and len(released["items"]) == 1


def test_historical_detail_failures_cannot_requalify_through_title_flags():
    failed = laptop(source="JD", title="背光键盘 独立数字小键盘 i7-14650HX",
                    source_url="https://item.jd.com/456.html", crawl_warning="detail_risk_verification")
    payload, rejected = revalidate_payload({"items": [failed, laptop()]})
    assert payload["count"] == 1 and payload["items"][0]["source"] == "ZOL"
    assert rejected[0]["reasons"] == ["unverified_detail"]


def test_screens_and_sparse_siblings_are_independent_of_input_order():
    a = laptop()
    b = laptop(refresh_rate=240)
    assert not compatible_sku(a, b)
    assert not compatible_sku(a, laptop(resolution="1920x1200"))
    assert compatible_sku(a, laptop(resolution="2560x1600"))
    assert not compatible_sku(a, laptop(gpu="AMD Radeon 890M"))
    assert build_identity_key(a) != build_identity_key(laptop(title="联想星河16 2025"))
    sparse = laptop(refresh_rate=None, source="JD", numeric_keypad=None)
    for rows in permutations([a, b, sparse]):
        accepted, rejected = merge_records(rows)
        assert len(accepted) == 2 and len(rejected) == 1
        assert {row["refresh_rate"] for row in accepted} == {165, 240}
        assert all(row["source_count"] == 1 for row in accepted)
    assert len(missing_configurations({"items": [a, b]}, {"items": [a, laptop(title="另一款")]})) == 1


def test_evidence_disagreements_and_dated_prices_keep_provenance():
    a = laptop(price=6000, brightness=400)
    b = laptop(price=5200, source="JD", source_url="https://item.jd.com/123.html",
               brightness=500, fetched_at="2026-12-15T00:00:00Z")
    item = merge_records([a, b])[0][0]
    assert "brightness" in item["conflicts"] and not item["multi_verified"]
    assert {e["source"] for e in item["field_evidence"]["brightness"]} == {"JD", "ZOL"}
    assert {(o["kind"], o["price"]) for o in item["offers"]} == {("retail", 5200), ("reference", 6000)}
    assert item["price"] == 5200 and item["price_url"] == b["source_url"]
    assert merge_records([a, dict(b, brightness=400)])[0][0]["multi_verified"]
    assert not merge_records([a, dict(b, crawl_warning="detail_delisted")])[0][0]["multi_verified"]


def test_parameter_verification_normalizes_display_aliases_without_mixing_variants():
    first = laptop(cpu="Ultra 9 275HX", gpu="NVIDIA GeForce RTX5070", dedicated_gpu=True)
    second = dict(first, source="PConline", source_url="https://product.pconline.com.cn/notebook/a/3.html",
                  cpu="Ultra9 275HX", gpu="NVIDIA GeForce RTX 5070")
    assert merge_records([first, second])[0][0]["multi_verified"]
    assert len(merge_records([first, dict(second, gpu="RTX 5070 Ti")])[0]) == 2
    assert not merge_records([first, dict(second, source_url=first["source_url"])])[0][0]["multi_verified"]


def test_unrecognized_nonempty_gpus_and_generic_integrated_names_cannot_vote_for_rtx():
    for graphics in ("Intel UHD Graphics", "Intel HD Graphics 620", "Intel(R) UHD Graphics",
                     "AMD Radeon Graphics", "AMD Radeon(TM) Graphics", "Intel Graphics",
                     "Uncatalogued GPU Model X"):
        a = laptop(title="星河 (RTX 4050)", gpu="RTX 4050", dedicated_gpu=True)
        b = laptop(title=a["title"], gpu=graphics, dedicated_gpu=None, source="JD",
                   source_url="https://item.jd.com/456.html")
        assert not compatible_sku(a, b) and not same_configuration(b, a)
        item = merge_records([b])[0][0]
        assert item["gpu_conflict"] and item["dedicated_gpu"] is None
        assert len(merge_records([a, b])[0]) == 2
        assert not compatible_sku(b, dict(b, gpu="Unknown Model Y"))


def test_disputed_cards_match_their_own_snapshot_without_merging_different_variants():
    from copy import deepcopy
    a = laptop(title="联想星河16 2025(RTX5080)", gpu="RTX 5070 Ti", dedicated_gpu=True)
    b = dict(a, memory_gb=64, source_url="https://detail.zol.com.cn/notebook/index21.shtml")
    c = dict(a, source="JD", source_url="https://item.jd.com/456.html")
    for entries in permutations([a, b, c]):
        rows, rejected = merge_records(entries)
        assert not rejected and len(rows) == 3
        assert all(row["gpu_conflict"] and row["source_count"] == 1 for row in rows)
        assert all(compatible_sku(row, row) and compatible_sku(row, deepcopy(row)) for row in rows)
        assert not missing_configurations({"items": rows}, {"items": deepcopy(rows)})
        replacement = deepcopy(rows)
        replacement[0]["evidence"]["gpu"] = "unrelated detail"
        assert missing_configurations({"items": rows}, {"items": replacement})


def test_sparse_title_and_detail_models_never_share_a_wildcard_bucket():
    from scripts.audit_pages_payload import audit_payload
    a = laptop(gpu="", dedicated_gpu=True, title="星河(RTX4050)", model="星河", refresh_rate=None)
    b = dict(a, title="星河", evidence={**a["evidence"], "gpu": "配备 RTX 4060"},
             source_url="https://detail.zol.com.cn/notebook/index21.shtml")
    first = dict(a, title="星河", refresh_rate=144, source_url="https://detail.zol.com.cn/notebook/index22.shtml")
    second = dict(first, refresh_rate=240, source_url="https://detail.zol.com.cn/notebook/index23.shtml")
    for inputs in permutations([a, b, first, second]):
        rows, rejected = merge_records(inputs)
        assert len(rows) == 4 and not rejected
        assert not audit_payload({"count": 4, "items": rows})
        models = {r["field_evidence"]["gpu"][0]["value"] for r in rows if not r["refresh_rate"]}
        assert models == {"RTX4050", "RTX4060"}
        assert all(row["configuration_ambiguous"] and row["source_count"] == 1 for row in rows)


def test_native_catalogue_buckets_and_distinct_processor_editions():
    for key, folder in ((2150106, 2151), (2139965, 2140), (2000, 2), (2001, 3)):
        row = laptop(source_url=f"https://detail.zol.com.cn/notebook/index{key}.shtml",
                     source_product_id=str(key), atomic_source_names=["ZOL"], gap_target=True,
                     spec_url=f"https://detail.zol.com.cn/{folder}/{key}/param.shtml")
        assert native_detail("ZOL", row)
        assert not native_detail("ZOL", dict(row, spec_url=row["spec_url"].replace(f"/{folder}/", f"/{folder-1}/")))
    facts = [fact(model="惠普战66 七代 锐龙版14英寸", size_inch="14英寸")]
    assert keyboard_fact_for("惠普战66 七代 酷睿版14英寸", facts) is None
    assert apply_keyboard_facts({"title": "惠普战66 七代 锐龙版14英寸"}, facts)["official_verified"]
    assert not apply_keyboard_facts({"title": "惠普战66 七代14英寸"}, facts).get("official_verified")


def test_display_resolution_is_not_a_gpu_and_legacy_flags_are_not_truthy_strings():
    for text in ("FHD 1920×1080", "QHD 2560", "FHD 144Hz", "UHD 3840x2160"):
        assert not gpu_model(text, integrated=True)
    for flag in ("false", "0", "否", 0, False):
        raw = laptop(title="星河 FHD 144Hz", gpu="Intel UHD Graphics 620", dedicated_gpu=flag)
        assert compatible_sku(raw, dict(raw, gpu="UHD 620"))
        result = revalidate_payload({"items": [raw]})[0]["items"][0]
        assert result["dedicated_gpu"] is False and not result["gpu_conflict"]


def test_arc_boards_and_processor_graphics_are_distinct():
    from scripts.catalog_evidence import exact_variant
    for model in ("Intel Arc A370M", "Arc A770M", "Intel Arc B580"):
        raw = laptop(gpu=model, dedicated_gpu=None, title="星河 (" + model + ")")
        result = merge_records([raw])[0][0]
        assert result["dedicated_gpu"] is True and exact_variant(raw, result)
        conflict = merge_records([dict(raw, title="星河 (RTX4050)")])[0][0]
        assert conflict["gpu_conflict"]
    for model in ("Intel Arc B390", "Intel Arc 140V"):
        assert not gpu_model(model)
        assert merge_records([laptop(gpu=model)])[0][0]["dedicated_gpu"] is False


def test_integrated_gpu_conflicts_keep_each_original():
    row = laptop(title="星河(Radeon 780M)", evidence={"gpu": "核芯显卡 AMD Radeon 890M"})
    item = merge_records([row])[0][0]
    assert item["gpu_conflict"] and item["dedicated_gpu"] is None
    facts = item["field_evidence"]["gpu"]
    assert {f["value"] for f in facts} == {"RADEON780M", "RADEON890M"}
    assert {f.get("raw") for f in facts} >= {row["title"], row["evidence"]["gpu"]}
    assert not compatible_sku(row, laptop(gpu="AMD Radeon 890M"))


def test_middle_provider_gpu_conflict_survives_all_orders_and_subsequent_recheck():
    item = laptop(gpu="", title="联想星河16 2025 集显")
    peer = dict(item, source="PConline", source_url="https://product.pconline.com.cn/notebook/a/3.html")
    disputed = dict(item, source="JD", source_url="https://item.jd.com/809.html",
                    dedicated_gpu_state="conflict", dedicated_gpu=None,
                    evidence={**item["evidence"], "gpu": "独立显卡"})
    for inputs in permutations([item, disputed, peer]):
        accepted, rejected = merge_records(inputs)
        assert len(accepted) == 1 and not rejected
        replay = revalidate_payload({"items": accepted})[0]["items"][0]
        for row in (accepted[0], replay):
            assert row["gpu_conflict"] and row["dedicated_gpu"] is None and not row["multi_verified"]
            reports = row["field_evidence"]["dedicated_gpu"]
            assert len(reports) == 3
            jd = next(r for r in reports if r["source"] == "JD")
            assert jd["raw"] == "独立显卡" and jd["value"] == "conflict"
        assert not same_configuration(disputed, item)


def test_compound_gpu_suffixes_accept_all_separator_positions():
    for gap in ("", " ", "-"):
        for join in ("", " ", "-"):
            for base, first, last in (("RTX 4070", "Ti", "SUPER"), ("RX 6850", "M", "XT")):
                full = f"{base}{gap}{first}{join}{last}"
                assert gpu_model(full) == base.replace(" ", "") + first.upper() + last
                assert not compatible_sku(laptop(gpu=full), laptop(gpu=base))


def test_recheck_ledger_is_written_in_a_new_directory(tmp_path, monkeypatch):
    import sys
    import json
    from scripts.preserve_publish_baseline import main
    baseline, candidate = tmp_path / "baseline.json", tmp_path / "candidate.json"
    baseline.write_text(json.dumps({"items": [laptop(), laptop(crawl_warning="blocked")]}))
    candidate.write_text(json.dumps({"items": []}))
    output = tmp_path / "new" / "nested" / "output.json"
    monkeypatch.setattr(sys, "argv", ["preserve", "--candidate", str(candidate), "--baseline",
                                     str(baseline), "--output", str(output)])
    assert main() == 0 and json.loads(output.read_bytes())["count"] == 1
    assert json.loads(output.with_suffix(".recheck.json").read_bytes())[0]["reasons"] == ["unverified_detail"]


def test_distinct_gpu_variants_cannot_exchange_keyboard_or_listing_evidence():
    for first, second in [("RTX 2070 SUPER", "RTX 2070"), ("RTX 2070 Max-Q", "RTX 2070"),
                          ("RX 9070 XT", "RX 9070 XTX"), ("RX 7600S", "RX 7600M"),
                          ("RTX 4070 Ti SUPER", "RTX 4070 Ti"), ("RX6850M XT", "RX6850M")]:
        assert gpu_model(first) != gpu_model(second)
        for left, right in permutations([first, second]):
            a = laptop(gpu=left, dedicated_gpu=True)
            b = laptop(gpu=right, dedicated_gpu=True, source="JD", numeric_keypad=None)
            assert not compatible_sku(a, b) and not same_configuration(b, a)
            accepted, rejected = merge_records([a, b])
            assert len(accepted) == len(rejected) == 1 and accepted[0]["source_count"] == 1
    assert gpu_model("NVIDIA RTX2070 MAX Q") == gpu_model("RTX 2070 Max-Q")
    assert gpu_model("RX6850MXT") == gpu_model("RX 6850M XT")
    row = laptop(title="星河16 (RTX 2070 SUPER)", gpu="RTX2070", dedicated_gpu=True)
    assert "gpu" in merge_records([row])[0][0]["conflicts"]


def test_optional_or_conflicting_keyboards_block_both_input_orders_and_gap_links():
    for field, feature in [("numeric_keypad", "数字小键盘"), ("keyboard_backlight", "背光键盘")]:
        for status, text in (("optional", feature + "（选配）"), ("conflict", feature + "，无" + feature)):
            a = laptop()
            b = laptop(source="JD", source_url="https://item.jd.com/123.html",
                       evidence={field: text}, **{field: None})
            for rows in permutations([a, b]):
                ok, rejected = merge_records(rows)
                assert not ok and len(rejected) == 1
                assert field in rejected[0]["conflicts"]
                report = next(e for e in rejected[0]["field_evidence"][field] if e["source"] == "JD")
                assert report["raw"] == text and report["value"] == status
                assert not same_configuration(b, a)
                assert not merge_records([a, dict(b, evidence={}, keyboard_states={field: status})])[0]
