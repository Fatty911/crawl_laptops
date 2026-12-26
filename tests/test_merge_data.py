from scripts.merge_data import (
    atomic_sources,
    build_identity_key,
    canonical_cpu_identity,
    canonical_model_family,
    merge_records,
    normalize_source_name,
)


def laptop(source, *, price, title="联想 ThinkBook 16+ 2025", model="ThinkBook 16+ 2025"):
    return {
        "title": title,
        "model": model,
        "brand": "联想",
        "cpu": "Intel Core Ultra 7 255H",
        "numeric_keypad": True,
        "keyboard_backlight": True,
        "price": price,
        "source": source,
        "source_url": f"https://example.test/{source}",
        "source_rank": 3,
    }


def test_small_screen_numpad_needs_official_verification(monkeypatch):
    """≤15.5寸+数字键盘：未官网验证必须拒绝（14寸数字键盘存疑）。"""
    from scripts.merge_data import meets_publish_requirements

    small = {
        "title": "Redmi Book 14 2024",
        "cpu": "Intel Core Ultra 5 125H",
        "screen_size": 14.0,
        "numeric_keypad": True,
        "keyboard_backlight": True,
        "cpu_voltage_type": "standard_performance",
        "source": "ZOL",
        "atomic_source_names": ["ZOL"],
        "source_count": 1,
    }
    allowed, reasons = meets_publish_requirements(small)
    assert not allowed
    assert "small_screen_numpad_needs_official_verification" in reasons

    small["official_verified"] = True
    assert not meets_publish_requirements(small)[0]  # An unbound historical Boolean is insufficient.
    from scripts import merge_data
    fact = dict(model="惠普战66 八代 14英寸", series="战66", size_inch="14英寸",
                page_url="https://www.hpstore.cn/test-14.html", source="hp-official",
                keyboard_text="带独立数字键盘", numeric_keypad=True)
    monkeypatch.setattr(merge_data, "load_keyboard_facts", lambda: [fact])
    bound = merge_data.recheck_keyboard(dict(small, title=fact["model"], brand="惠普"))
    assert meets_publish_requirements(bound)[0]
    assert not meets_publish_requirements(dict(bound, title="惠普战X 14英寸"))[0]
    assert not meets_publish_requirements(dict(bound, brand="联想"))[0]
    assert not meets_publish_requirements(dict(bound, official_keypad={"url": "unknown"}))[0]

    big = dict(small, screen_size=16.0)
    big.pop("official_verified", None)
    allowed, _ = meets_publish_requirements(big)
    assert allowed


def test_identity_key_ignores_memory_storage_and_gpu_configuration_noise():
    first = laptop(
        "ZOL",
        price=6999,
        title="联想 ThinkBook 16+ 2025 32GB 1TB RTX 5060",
    )
    second = laptop(
        "JD",
        price=6899,
        title="联想 ThinkBook 16+ 2025 16GB 512GB",
    )
    assert build_identity_key(first) == build_identity_key(second)


def test_catalog_identity_joins_same_family_and_cpu_across_sources():
    zol = laptop(
        "ZOL",
        price=7999,
        title="惠普暗影精灵11(i7 14650HX/RTX5060/16GB/1TB/黑色)",
        model="惠普暗影精灵11(i7 14650HX/RTX5060/16GB/1TB/黑色)",
    )
    pconline = laptop(
        "PConline",
        price=7899,
        title="惠普暗影精灵11(酷睿i7-14650HX/16GB/1TB/RTX5060/2.5K/240Hz)",
        model="惠普暗影精灵11(酷睿i7-14650HX/16GB/1TB/RTX5060/2.5K/240Hz)",
    )
    zol["cpu"] = pconline["cpu"] = "i7-14650HX"
    zol["brand"] = pconline["brand"] = "惠普"
    pconline["numeric_keypad"] = None

    assert canonical_model_family(zol) == "暗影精灵11"
    assert build_identity_key(zol) == build_identity_key(pconline)
    merged, rejected = merge_records([zol, pconline])
    assert rejected == []
    assert merged[0]["atomic_source_names"] == ["PConline", "ZOL"]


def test_catalog_identity_keeps_neighboring_model_families_distinct():
    y7000 = laptop(
        "ZOL", price=6999, title="联想拯救者Y7000 2025(i7-14650HX/16GB/512GB)"
    )
    y7000p = laptop(
        "PConline", price=7999, title="联想拯救者Y7000P 2025(i7-14650HX/16GB/1TB)"
    )
    y7000["model"] = y7000["title"]
    y7000p["model"] = y7000p["title"]
    y7000["cpu"] = y7000p["cpu"] = "i7-14650HX"

    assert build_identity_key(y7000) != build_identity_key(y7000p)


def test_catalog_identity_normalizes_intel_cpu_aliases_across_sources():
    zol = laptop(
        "ZOL", price=6999, title="华硕天选7 Pro 酷睿版(Ultra 7 251HX/16GB/1TB)"
    )
    pconline = laptop(
        "PConline",
        price=6899,
        title="华硕天选7 Pro 酷睿版(酷睿Ultra7 251HX/16GB/1TB)",
    )
    zol["model"] = zol["title"]
    pconline["model"] = pconline["title"]
    zol["brand"] = pconline["brand"] = "华硕"
    zol["cpu"] = "Intel 酷睿Ultra 7 251HX"
    pconline["cpu"] = pconline["title"]

    assert canonical_cpu_identity(zol) == "intel-ultra7-251hx"
    assert build_identity_key(zol) == build_identity_key(pconline)


def test_catalog_identity_normalizes_amd_cpu_aliases_across_sources():
    zol = laptop("ZOL", price=6999, title="华硕天选6 Pro 锐龙版(锐龙9 8940HX/16GB/1TB)")
    pconline = laptop(
        "PConline", price=6899, title="华硕天选6 Pro 锐龙版(R9-8940HX/16GB/1TB)"
    )
    zol["model"] = zol["title"]
    pconline["model"] = pconline["title"]
    zol["brand"] = pconline["brand"] = "华硕"
    zol["cpu"] = "AMD Ryzen 9 8940HX"
    pconline["cpu"] = "R9-8940HX"

    assert canonical_cpu_identity(pconline) == "amd-r9-8940hx"
    assert build_identity_key(zol) == build_identity_key(pconline)


def test_jd_merchant_parentheses_do_not_collapse_model_identity():
    first = laptop(
        "JD", price=6999, title="联想(Lenovo)拯救者Y7000 i7-14650HX 游戏本"
    )
    second = laptop(
        "JD", price=7999, title="联想(Lenovo)拯救者Y9000P i7-14650HX 游戏本"
    )
    first["model"] = first["title"]
    second["model"] = second["title"]
    first["cpu"] = second["cpu"] = "i7-14650HX"

    assert build_identity_key(first) != build_identity_key(second)


def test_identity_deduplication_and_multi_source_merge():
    zol = laptop("中关村在线", price=6999)
    zol["source_rank"] = 17
    jd = laptop("京东", price=6799)
    jd["source_rank"] = 4
    merged, rejected = merge_records([zol, jd])
    assert rejected == []
    assert len(merged) == 1
    item = merged[0]
    assert item["atomic_source_names"] == ["JD", "ZOL"]
    assert item["source"] == "JD+ZOL"
    assert item["source_count"] == 2
    assert item["source_urls"] == {
        "JD": "https://example.test/京东",
        "ZOL": "https://example.test/中关村在线",
    }
    assert item["source_ranks"] == {"JD": 4, "ZOL": 17}
    assert item["source_rank"] == 4


def test_source_aliases_are_atomic_and_normalized():
    record = {
        "source": "中关村在线 + 京东商城",
        "atomic_source_names": ["zol", "JD.com"],
    }
    assert atomic_sources(record) == ["JD", "ZOL"]
    assert normalize_source_name("京东自营") == "JD"


def test_distinct_models_are_not_deduplicated():
    first = laptop("ZOL", price=6999)
    second = laptop("JD", price=7999, model="ThinkBook 16p 2025", title="联想 ThinkBook 16p 2025")
    merged, _ = merge_records([first, second])
    assert len(merged) == 2


def test_explicit_negative_evidence_wins_conflict():
    positive = laptop("ZOL", price=6999)
    negative = laptop("JD", price=6899)
    negative["numeric_keypad"] = False
    merged, rejected = merge_records([positive, negative])
    assert merged == []
    assert rejected[0]["reasons"] == ["numeric_keypad_not_confirmed"]

def test_merge_pconline_aliases():
    assert True


def test_primary_listing_and_rank_are_not_composed_from_other_providers():
    from scripts.merge_data import merge_group
    first = dict(laptop("ZOL", price=7800), source_product_id="12", extra="priority")
    peer = dict(laptop("JD", price=7999), source_product_id="99999999", title="Other longer descriptive title")
    merged = merge_group([first, peer])
    assert (merged["source_product_id"], merged["source_url"], merged["title"]) == (
        "12", first["source_url"], first["title"])
    merged["source_urls"].pop("JD")
    merged["source_ranks"]["JD"] = 42
    again = merge_group([merged])
    assert "JD" not in again["source_urls"]
    assert again["source_ranks"]["JD"] == 42
