"""Reviewed ownership corrections never relax admission or claim older observations."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts import gap_evidence as links
from scripts.aws_batch import ENCODING, digest

PROOF = json.loads((Path(__file__).resolve().parents[1] / "config/pconline_ownership.json").read_bytes())
PC = "PConline"


def example():
    def laptop(key, size):
        identity = PROOF[key]
        return dict(identity, source="ZOL", atomic_source_names=["ZOL"], source_count=1,
                    source_urls={"ZOL":identity["source_url"]}, source_ranks={"ZOL":93},
                    brand="华硕", cpu="Ryzen 9 9955HX", dedicated_gpu=True,
                    gpu="NVIDIA GeForce RTX5060", memory_gb=size, storage_gb=1024,
                    screen_size=18, resolution="2560×1600", refresh_rate=300,
                    numeric_keypad=True, keyboard_backlight=True)
    previous = laptop("previous", 16)
    previous.update(source="PConline+ZOL", atomic_source_names=[PC,"ZOL"], source_count=2)
    previous["source_urls"][PC] = PROOF["observed"]["source_url"]
    previous["source_ranks"][PC] = 93
    return dict(items=[previous, laptop("target", 32)], sources=[PC,"ZOL"],
                pipeline={"gap":{"total":2}}, aws=dict(PROOF["origin"], kind="gap",
                counts={"ZOL":120,PC:120}, failed=["JD"], sourceCommits={"ZOL":"b"*40}))


def test_proof_comparison_uses_selected_fields_even_with_nested_values():
    record = {"counts": {PC: 120}, "failed": ["JD"], "period": "20261228"}
    assert links._includes_fields(record, {"period":"20261228"})
    assert links._includes_fields(record, {"counts":{PC:120}, "failed":["JD"]})
    assert not links._includes_fields(record, {"missing":None})
    assert not links._includes_fields(record, {"counts":{PC:119}})


def test_bare_link_moves_once_with_no_rank_price_or_keyboard_inheritance():
    data = example()
    assert links.correct_reviewed_owner(data)
    old, new = data["items"]
    assert old["source_count"] == 1 and old["source_ranks"] == {"ZOL":93}
    assert PC not in old["source_urls"]
    assert new["source_urls"][PC] == PROOF["observed"]["source_url"]
    assert PC not in new["source_ranks"] and not new.get("price")
    assert new["keyboard_unverified_sources"] == [PC]
    assert new["numeric_keypad"] and new["keyboard_backlight"]
    assert data["pipeline"]["gap"] == {"total":2}
    snapshot = deepcopy(data)
    assert not links.correct_reviewed_owner(data)
    assert data == snapshot


@pytest.mark.parametrize("fault", ["origin","other_owner","duplicate","occupied","memory","timestamp",
                                   "gpu","screen","title","ambiguous","old_fact","old_price","rank"])
def test_unproven_or_already_evidenced_link_is_untouched(fault):
    data = example()
    a, b = data["items"]
    if fault == "origin":
        data["aws"]["sha256"] = "a"*64
    elif fault == "other_owner":
        data["items"].append(deepcopy(a))
    elif fault == "duplicate":
        data["items"].append(deepcopy(b))
    elif fault == "occupied":
        b["source_urls"][PC] = "https://product.pconline.com.cn/notebook/asus/999.html"
    elif fault == "memory":
        b["memory_gb"] = 16
    elif fault == "timestamp":
        data["aws"]["period"] = "20261227"
    elif fault == "gpu":
        b["gpu"] = "RTX5070"
    elif fault == "screen":
        b["refresh_rate"] = 165
    elif fault == "title":
        a["title"] += "另一版本"
    elif fault == "ambiguous":
        a["configuration_ambiguous"] = True
    elif fault == "old_fact":
        a["listing_evidence"] = {PC:{"title":a["title"]}}
    elif fault == "old_price":
        a["offers"] = [{"source":PC,"price":5000}]
    else:
        a["source_ranks"][PC] = 821
    snapshot = deepcopy(data)
    assert not links.correct_reviewed_owner(data)
    assert data == snapshot


def test_an_unsealed_batch_cannot_supply_price_or_rank():
    data = example()
    snapshot = deepcopy(data)
    with pytest.raises(ValueError, match="sealed"):
        links.correct_reviewed_owner(data, {"sources":{PC:[PROOF["observed"]]}})
    assert data == snapshot


@pytest.mark.parametrize("alter", ["none", "competing", "stale_quote", "wrong_source", "changed_specs"])
def test_only_the_bound_detail_can_supply_a_dated_quote(monkeypatch, alter):
    data = example()
    origin = data["aws"]
    row = deepcopy(PROOF["observed"])
    row.update(price=14499, price_url=row["spec_url"], price_checked_at=row["fetched_at"], source_rank=448)
    batch = dict(kind="gap", period=origin["period"], commit=origin["producer"], sources={PC:[row]})
    if alter == "competing":
        other = deepcopy(row)
        for field in ("source_url","spec_url","price_url","source_product_id"):
            other[field] = other[field].replace("2891691","1234567")
        batch["sources"][PC].append(other)
    elif alter == "stale_quote":
        row["price_checked_at"] = "2026-11-27T01:00:00+00:00"
    elif alter == "wrong_source":
        row["price_url"] = row["source_url"]
    elif alter == "changed_specs":
        row["evidence"]["memory_gb"] = "16GB"
    # Synthetic batches use their own digest, never the production batch hash.
    proof = deepcopy(PROOF)
    proof["origin"]["sha256"] = origin["sha256"] = digest(json.dumps(batch, **ENCODING).encode())
    original = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: json.dumps(proof).encode()
                        if p.name=="pconline_ownership.json" else original(p))
    if alter == "none":
        assert links.correct_reviewed_owner(data, batch)
        new = data["items"][1]
        assert new["price"] == row["price"] and new["price_checked_at"] == row["price_checked_at"]
        assert new["source_ranks"][PC] == 448
    else:
        snapshot = deepcopy(data)
        with pytest.raises(ValueError):
            links.correct_reviewed_owner(data, batch)
        assert data == snapshot
