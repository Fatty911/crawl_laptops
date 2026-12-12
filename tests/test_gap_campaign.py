from datetime import datetime
import json
from pathlib import Path

import pytest

from scripts import aws_batch as batch, aws_collect as collect, aws_pipeline as pipeline
from scripts.gap_evidence import attach_links

SHA = "a" * 40
DAY = "20261213"
TITLE = "惠普暗影精灵11(酷睿i7-14650HX/16GB/1TB/RTX5060/2.5K/240Hz)"


def at(day=13, clock="10:30"):
    return datetime.fromisoformat(f"2026-12-{day}T{clock}:00+08:00")


def listing(n=1):
    url = f"https://product.pconline.com.cn/notebook/hp/{n}.html"
    return dict(title=TITLE, source="PConline", brand="惠普", atomic_source_names=["PConline"],
                source_product_id=str(n), source_url=url, spec_url=url.replace(".html", "_detail.html"),
                source_rank=n, cpu="i7-14650HX", gpu="RTX5060", dedicated_gpu=True, memory_gb=16,
                storage_gb=1024, screen_size=16, gap_target=True, fetched_at=at().isoformat())


def published():
    return dict(title=TITLE, brand="惠普", cpu="i7-14650HX", gpu="RTX 5060", dedicated_gpu=True,
                memory_gb=16, storage_gb=1024, screen_size=16, source="ZOL", source_count=1,
                source_urls={"ZOL": "https://detail.zol.com.cn/notebook/index123.shtml"},
                atomic_source_names=["ZOL"], numeric_keypad=True, keyboard_backlight=True)


def primary(root):
    batch.atomic(root / "state.json", dict(period="20261201", phase="accepted", commit=SHA))
    batch.atomic(root / "accepted.json", {"ZOL": [published()]})


def test_short_lived_timer_and_page_rotation():
    timer = (Path(__file__).resolve().parents[1] / "deploy/crawl-laptops-gap.timer").read_text()
    assert "2026-12-13..15,17..20 10:30:00 Asia/Shanghai" in timer
    assert "Persistent=false" in timer and "Unit=crawl-laptops.service" in timer
    for source in batch.HOSTS:
        pages = [p for day in batch.GAP_DAYS for p in collect.gap_pages(source, day) if p != 1]
        assert len(pages) == len(set(pages))
    assert "20261216" not in batch.GAP_DAYS


def test_schedule_skips_night_end_and_missing_increment(tmp_path, monkeypatch):
    primary(tmp_path)
    assert pipeline.scheduled_tick(tmp_path, at(13, "02:30"), SHA) == "outside Beijing daytime"
    assert pipeline.scheduled_tick(tmp_path, at(12), SHA) == "accepted"
    assert pipeline.scheduled_tick(tmp_path, at(13, "16:30"), SHA) == "gap collection closed"
    calls = []
    monkeypatch.setattr(pipeline, "collect", lambda folder, cache: calls.append(folder.name))
    assert pipeline.scheduled_tick(tmp_path, at(16), SHA) == "retry"
    assert calls == ["20261216"]
    batch.atomic(tmp_path / "state.json", dict(period="20261216", phase="accepted", commit=SHA))
    assert pipeline.scheduled_tick(tmp_path, at(21), SHA) == "accepted"
    assert not (tmp_path / "gaps/20261221").exists()


def test_gap_separate_ledger_bound_to_actual_day_and_source(tmp_path, monkeypatch):
    primary(tmp_path)
    original = [(file, file.read_bytes()) for file in tmp_path.iterdir()]
    calls = []
    monkeypatch.setattr(pipeline, "freeze_peer_targets", lambda _: "f" * 64)

    def collect_one(folder, cache, gap):
        assert gap and cache == tmp_path / "accepted.json"
        calls.append(folder.name)
        batch.atomic(folder / "PConline.json", [listing(i) for i in range(1, 51)])

    monkeypatch.setattr(pipeline, "collect", collect_one)
    monkeypatch.setattr(pipeline, "github_api", lambda: type("Fake", (), {
        "request": lambda *_: {"sha": SHA, "commit": {"tree": {"sha": SHA}}}})())
    monkeypatch.setattr(pipeline, "cnb", lambda *_: {"commit": {"sha": SHA, "commit": {"tree": {"sha": SHA}}}})
    monkeypatch.setattr(pipeline, "upload", lambda *_: 5)
    monkeypatch.setattr(pipeline, "hosted_delivery", lambda *_: "verify")
    monkeypatch.setattr(pipeline, "readback", lambda *_: {"multi_after": 28})
    assert pipeline.scheduled_tick(tmp_path, at(), SHA) == "retry"
    assert pipeline.scheduled_tick(tmp_path, at(13, "11:30"), SHA) == "accepted"
    assert pipeline.scheduled_tick(tmp_path, at(13, "12:30"), SHA) == "accepted"
    assert calls == [DAY, DAY]
    assert all(f.read_bytes() == data for f, data in original)
    folder = tmp_path / "gaps" / DAY
    receipt = json.loads((folder / "receipt.json").read_bytes())
    assert receipt["coverage"] == {"multi_after": 28}
    assert receipt["origin"]["kind"] == "gap"
    raw = json.loads((folder / batch.ASSET).read_bytes())
    for bad in [dict(raw, started=at(13, "20:30").isoformat()), dict(raw, kind="increment"),
                dict(raw, baseline_sha256=""), dict(raw, sources={"PConline": [listing()]})]:
        content = json.dumps(bad).encode()
        with pytest.raises(ValueError):
            batch.check_batch(content, batch.digest(content), DAY, SHA)


def test_specific_missing_variant_beats_unrelated_rank_head():
    cards = {i: dict(listing(i), title=f"中央{i}(i5-12500H/16GB/1TB)") for i in range(1, 140)}
    cards[140] = listing(140)
    result = collect.choose_ranked("PConline", cards, {"published": [published()]}, gap=True)
    assert len(result) == 120 and result[0]["source_rank"] == 140
    assert sum(r["gap_target"] for r in result) == 1


def test_no_candidates_requires_complete_observations(tmp_path, monkeypatch):
    primary(tmp_path)
    monkeypatch.setattr(pipeline, "freeze_peer_targets", lambda _: "b" * 64)

    def scan(folder, cache, gap):
        for source in batch.HOSTS:
            rows = [dict(listing(i), source=source, atomic_source_names=[source],
                         source_url=f"https://{batch.HOSTS[source]}/{i}", gap_target=False) for i in range(1, 51)]
            batch.atomic(folder / (source + ".json"), rows)

    monkeypatch.setattr(pipeline, "collect", scan)
    assert pipeline.scheduled_tick(tmp_path, at(), SHA) == "no_candidates"
    assert not (tmp_path / "gaps" / DAY / batch.ASSET).exists()


@pytest.mark.parametrize("patch", [{"source_product_id": "2"}, {"gpu": "RTX5070"}, {"memory_gb": 32},
                                    {"storage_gb": 512}, {"screen_size": 14}, {"cpu": "i7-13650HX"},
                                    {"gap_target": False}, {"crawl_warning": "ranking_only"},
                                    {"keyboard_backlight": False}, {"spec_url": ""}])
def test_invalid_or_conflicting_evidence_is_never_counted(patch):
    item = published()
    stats = attach_links({"items": [item], "sources": ["ZOL"]},
                         {"period": DAY, "sources": {"PConline": [{**listing(), **patch}]}})
    assert stats["multi_after"] == 0
    assert item == published()


def test_unique_native_link_and_idempotent_coverage():
    item = published()
    payload = {"items": [item], "sources": ["ZOL"]}
    data = {"period": DAY, "sources": {"PConline": [listing(), listing(2)]}}
    assert attach_links(payload, data)["multi_after"] == 0
    data["sources"]["PConline"].pop()
    assert attach_links(payload, data)["added_links"] == {"PConline": 1}
    assert attach_links(payload, data)["added_links"] == {}
    assert item["source_count"] == 2 and item["source_urls"]["PConline"] == listing()["source_url"]
    assert item["keyboard_backlight"] and item["numeric_keypad"]
