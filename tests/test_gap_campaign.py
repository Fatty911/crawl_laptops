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
    assert "2026-12-13..15,17..20 08:25:00 Asia/Shanghai" in timer
    assert "RandomizedDelaySec=10min" in timer and "FixedRandomDelay=no" in timer
    assert "AccuracySec=1s" in timer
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


@pytest.mark.parametrize("clock", ["08:25", "08:30", "08:35", "10:30"])
def test_gap_separate_ledger_bound_to_actual_day_and_source(tmp_path, monkeypatch, clock):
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
    assert pipeline.scheduled_tick(tmp_path, at(13, clock), SHA) == "retry"
    assert pipeline.scheduled_tick(tmp_path, at(13, "11:30"), SHA) == "accepted"
    assert pipeline.scheduled_tick(tmp_path, at(13, "12:30"), SHA) == "accepted"
    assert calls == [DAY, DAY]
    assert all(f.read_bytes() == data for f, data in original)
    folder = tmp_path / "gaps" / DAY
    receipt = json.loads((folder / "receipt.json").read_bytes())
    assert receipt["coverage"] == {"multi_after": 28}
    assert receipt["origin"]["kind"] == "gap"
    raw = json.loads((folder / batch.ASSET).read_bytes())
    assert raw["started"] == at(13, clock).isoformat()
    for bad in [dict(raw, started=at(13, "08:24").isoformat()),
                dict(raw, started=at(13, "20:30").isoformat()), dict(raw, kind="increment"),
                dict(raw, baseline_sha256=""), dict(raw, sources={"PConline": [listing()]})]:
        content = json.dumps(bad).encode()
        with pytest.raises(ValueError):
            batch.check_batch(content, batch.digest(content), DAY, SHA)


def test_early_window_cannot_start_increment_or_overtake_pending_work(tmp_path):
    assert pipeline.scheduled_tick(tmp_path, at(13, "08:24"), SHA) == "outside Beijing daytime"
    assert pipeline.scheduled_tick(tmp_path, at(13, "08:30"), SHA) == "waiting for increment"
    assert not list(tmp_path.iterdir())
    primary(tmp_path)
    for day in (12, 16, 21):
        assert pipeline.scheduled_tick(tmp_path, at(day, "08:30"), SHA) == "outside Beijing daytime"
    assert pipeline.scheduled_tick(tmp_path, at(17, "08:30"), SHA) == "waiting for increment"
    assert pipeline.tick(tmp_path, at(13, "08:30"), SHA) == "outside Beijing daytime"
    folder = tmp_path / "gaps" / DAY
    folder.mkdir(parents=True)
    batch.atomic(folder / "state.json", {"handoff": {"input": "pending"}})
    batch.atomic(folder / batch.ASSET, {})
    assert pipeline.scheduled_tick(tmp_path, at(14, "08:35"), SHA) == "waiting for prior handoff"
    assert not (folder.parent / "20261214").exists()


def test_pacing_samples_each_interval_and_stops_before_deadline(monkeypatch):
    clock = [10.0]
    intervals = iter([5.0, 10.0, 7.25])

    def sample(lo, hi):
        assert (lo, hi) == (5.0, 10.0)
        return next(intervals)

    monkeypatch.setattr(collect.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(collect.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(collect.random, "uniform", sample)
    pacer = collect.RequestPacer()
    assert pacer.wait(32) and clock[0] == 10
    assert pacer.wait(32) and clock[0] == 15
    clock[0] += 1
    assert pacer.wait(32) and clock[0] == 25
    assert not pacer.wait(32) and clock[0] == 25


@pytest.mark.parametrize("gap_day", [DAY, None])
def test_worker_shares_one_pacer_across_sources(tmp_path, monkeypatch, gap_day):
    class Morning(datetime):
        @classmethod
        def now(cls, tz=None):
            return at(13, "08:25").astimezone(tz)

    seen = {}
    def capture(source, old, deadline, peers, day, pacer):
        seen[source] = (day, pacer)
        return [dict(listing(i), source=source, atomic_source_names=[source],
                     source_url=f"https://{batch.HOSTS[source]}/{i}") for i in range(1, 51)]

    monkeypatch.setattr(collect, "datetime", Morning)
    monkeypatch.setattr(collect, "check_isolation", lambda: None)
    monkeypatch.setattr(collect, "check_strategy", lambda: None)
    monkeypatch.setattr(collect, "check_live", lambda: 2)
    monkeypatch.setattr(collect, "collect", capture)
    batch.atomic(tmp_path / "peer-targets.json", [published()])
    collect.worker(tmp_path, tmp_path / "cache", gap_day)
    assert set(seen) == set(batch.HOSTS)
    day, shared = seen["JD"]
    assert day == gap_day and isinstance(shared, collect.RequestPacer)
    assert all(pacer is shared for _, pacer in seen.values())


def test_rankings_details_redirects_and_retries_share_transport_clock(monkeypatch):
    clock = [100.0]
    starts = []
    monkeypatch.setattr(collect.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(collect.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(collect.random, "uniform", lambda *_: 7.5)

    def send(adapter, request, **kwargs):
        starts.append(clock[0])
        response = collect.requests.Response()
        response.url = request.url
        response.request = request
        response._content = b""
        response.status_code = 200
        if len(starts) == 1:
            response.status_code = 302
            response.headers["Location"] = "/redirect"
        return response

    monkeypatch.setattr(collect.requests.adapters.HTTPAdapter, "send", send)
    pacer = collect.RequestPacer()
    url = listing()["source_url"]
    with collect.session_for(url, pacer, 130) as ranking, collect.session_for(url, pacer, 130) as details:
        ranking.get(url)
        ranking.get_adapter(url).max_retries.new().sleep()
        details.get(url)
        with pytest.raises(collect.requests.Timeout):
            details.get(url)
    assert starts == [100, 107.5, 122.5]


def test_budget_covers_normal_three_source_pacing():
    pages = sum(count + 1 for _, count, _ in collect.SOURCES.values())
    requests = pages + len(batch.HOSTS) * batch.MAX_ROWS
    assert collect.COLLECTION_SECONDS > (requests - 1) * collect.REQUEST_INTERVAL[1]
    assert collect.COLLECTION_SECONDS + 300 + 60 < 75 * 60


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
