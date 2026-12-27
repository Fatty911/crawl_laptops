"""Verify data migrations against synthetic listings and immutable local facts."""
from copy import deepcopy
from pathlib import Path
import json

import pytest

from scripts import aws_batch as batch, pc_reviewed as pc
from scripts.gap_evidence import attach_links
from scripts.recover_pc_evidence import archived_rows, reviewed_rows


def test_dated_igpu_link_requires_matching_year_and_complete_screen():
    # This real public observation has a year only inside its parameter table.
    facts = pc.observations()
    row = next(r for r in reviewed_rows({url: f["title"] for url, f in facts.items()})
               if r["source_product_id"] == "2191119")
    assert row["dedicated_gpu"] is False and "source_rank" not in row
    zol = "https://detail.zol.com.cn/notebook/index1996530.shtml"
    def product(year):
        title = f"雷神T-BOOK 16D {year}(i7 13620H/32GB/1TB)"
        return dict(title=title, model=title, brand="雷神", cpu="i7 13620H", memory_gb=32,
                    storage_gb=1024, dedicated_gpu=False, gpu="", resolution="2560×1600",
                    screen_size=16, refresh_rate=120, source="ZOL", atomic_source_names=["ZOL"],
                    source_url=zol, source_urls={"ZOL": zol}, source_count=1,
                    numeric_keypad=True, keyboard_backlight=True)
    def apply(items, observation):
        return attach_links({"items": items, "sources":["ZOL"]},
                            {"period":"20261227", "sources":{"PConline":[observation]}})

    accepted = product("2024")
    assert apply([accepted], row)["added_links"] == {"PConline": 1}
    assert not accepted.get("source_ranks")
    proof = accepted["listing_evidence"]["PConline"]
    assert proof["detail_sha256"] == row["detail_sha256"] and proof["launch_date"] == "2024年"
    assert accepted["price_checked_at"] == row["fetched_at"]
    for variant in (product("2025"), dict(product("2024"), refresh_rate=165),
                    dict(product("2024"), memory_gb=24), dict(product("2024"), dedicated_gpu=True)):
        assert not apply([variant], row)["added_links"]
    for key in ("pc_year", "pc_model", "memory_gb", "storage_gb", "gpu"):
        altered = deepcopy(row)
        del altered["evidence"][key]
        assert not apply([product("2024")], altered)["added_links"]
    assert not apply([product("2024"), product("")], row)["added_links"]


def test_only_disproved_pair_is_detached_and_price_and_proofs_do_not_leak():
    fact = next(f for f in pc.observations().values() if "disputed_pair" in f)
    url, old = fact["url"], fact["disputed_pair"]
    row = dict(old, source_urls={"PConline": url, "ZOL": old["source_url"]},
               source_count=2, source="ZOL+PConline", atomic_source_names=["PConline","ZOL"],
               source_ranks={"PConline":4,"ZOL":50}, price=11999, price_url=url,
               listing_evidence={"PConline": {"title":fact["title"]}},
               offers=[{"source":"PConline", "url":url}], numeric_keypad=True, keyboard_backlight=True,
               field_evidence={"gpu":[{"source":"PConline", "url":url}]})
    for key in ("source_url", "gpu", "storage_gb", "title"):
        assert not pc.detach_disproved_link(dict(row, **{key:None}))
    assert pc.detach_disproved_link(row) and not pc.detach_disproved_link(row)
    assert row["source_count"] == 1 and row["source"] == "ZOL"
    assert row["numeric_keypad"] and row["keyboard_backlight"] and row["source_rank"] == 50
    assert not row["offers"] and not row["price"] and not row["field_evidence"]["gpu"]
    assert not row["listing_evidence"] and url not in row["source_urls"].values()
    assert row["pc_link_exclusion"]["detail_sha256"] == fact["detail_sha256"]


def test_unchanged_refresh_keeps_dated_proof_but_never_replays_keyboard_or_rank():
    from scripts.preserve_publish_baseline import _retain_pc_proof
    url = "https://product.pconline.com.cn/notebook/acme/95.html"
    owner = "https://detail.zol.com.cn/notebook/index22.shtml"
    base = dict(title="Test model", source="ZOL", cpu="i7-13620H", source_url=owner, source_urls={"ZOL": owner},
                memory_gb=32, storage_gb=1024, dedicated_gpu=False, numeric_keypad=True, keyboard_backlight=True)
    stamp = "2026-12-27T00:45:00Z"
    proof = dict(source="PConline", url=url, checked_at=stamp, value=32)
    old = dict(base, source_urls={"ZOL": owner, "PConline":url}, source_ranks={"PConline":9},
               listing_evidence={"PConline": {"title":"Test model", "source_url":url}},
               keyboard_unverified_sources=["PConline"], field_evidence={"memory_gb":[proof], "numeric_keypad":[proof]},
               offers=[dict(proof, price=6299, kind="reference")])
    for other in (dict(base, title="Another model"), dict(base, storage_gb=512)):
        _retain_pc_proof(old, other)
        assert "offers" not in other and "listing_evidence" not in other
    _retain_pc_proof(old, base)
    assert base["field_evidence"] == {"memory_gb":[proof]}
    assert base["offers"][0]["checked_at"] == stamp
    assert "source_ranks" not in base and base["keyboard_unverified_sources"] == ["PConline"]


def test_archive_must_match_the_accepted_batch(tmp_path):
    folder = tmp_path/"20261227"
    folder.mkdir()
    rows = [dict(source="PConline", atomic_source_names=["PConline"], title="模型",
                 source_url=f"https://product.pconline.com.cn/notebook/demo/{n}.html",
                 source_product_id=str(n), source_rank=n) for n in range(1, 51)]
    data = dict(schema=1, period=folder.name, kind="gap", started="2026-12-27T00:34:00Z",
                commit="a"*40, baseline_sha256="b"*64, sources={"PConline": rows},
                failed={"JD":"incomplete", "ZOL":"incomplete"})
    batch.atomic(folder/batch.ASSET, data)
    sha = batch.digest((folder/batch.ASSET).read_bytes())
    receipt = dict(phase="accepted", delivery="verified", period=folder.name, origin=batch.lineage(data,sha),
                   published="cnb-data-"+batch.tag(folder.name,sha))
    batch.atomic(folder/"receipt.json", receipt)
    assert archived_rows(folder) == (sha, rows)
    for k in ("delivery","phase","published"):
        batch.atomic(folder/"receipt.json", dict(receipt, **{k:"wrong"}))
        with pytest.raises(ValueError):
            archived_rows(folder)
    batch.atomic(folder/"receipt.json", receipt)
    (folder/batch.ASSET).write_bytes(b"[]")
    with pytest.raises(ValueError):
        archived_rows(folder)


def test_title_substitution_cannot_create_a_verified_quote():
    assert not list(reviewed_rows({url: "另一款" for url in pc.observations()}))
