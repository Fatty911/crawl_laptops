from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import pytest
import yaml

from scripts import aws_batch as batch, aws_collect as collect, aws_pipeline as pipeline
from scripts import aws_mihomo
from scripts.merge_data import build_payload, meets_publish_requirements, merge_records
from scripts.preserve_publish_baseline import preserve
from scripts.verify_publish_superset import main as verify

NOW = datetime(2026, 12, 12, 3, tzinfo=timezone.utc)
COMMIT = "a" * 40


def rows(source="ZOL", count=50):
    return [dict(source=source, source_rank=i, title=f"Notebook {i}", model=f"Notebook {i}",
                 source_product_id=str(i), source_url=f"https://{batch.HOSTS[source]}/product/{i}",
                 atomic_source_names=[source], cpu="i9-14900HX", numeric_keypad=True,
                 keyboard_backlight=True, fetched_at=NOW.isoformat(), evidence={"cpu": "i9-14900HX"})
            for i in range(1, count + 1)]


def snapshot():
    return dict(period="20261201", started=NOW.isoformat(), schema=1, commit=COMMIT,
                sources={"ZOL": rows()}, failed={"JD": "incomplete", "PConline": "incomplete"})


def test_schedule_and_sole_collector():
    for date, before, after in [("2026-12-16", "20261201", "20261216"),
                                ("2027-01-01", "20261216", "20270101")]:
        at = datetime.fromisoformat(date + "T10:30:00+08:00")
        assert batch.period(at - timedelta(seconds=1)) == before
        assert batch.period(at) == after
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".cnb.yml").read_text(encoding="utf8"))["main"]
    assert not any("crontab" in event for event in workflow)
    stages = str(workflow["api_trigger"])
    assert "scripts.process_aws_batch" in stages and "scripts/crawl_" not in stages
    timer = (root / "deploy/crawl-laptops.timer").read_text()
    assert "01,16 10:30:00 Asia/Shanghai" in timer
    assert "11..16:00,30:00 Asia/Shanghai" in timer
    assert "Persistent=true" not in timer and "OnBootSec" not in timer and "OnUnitInactiveSec" not in timer


@pytest.mark.parametrize("clock", ["02:30", "10:29", "17:00", "23:59"])
def test_night_boot_and_delayed_retry_cannot_start_collection(tmp_path, clock):
    at = datetime.fromisoformat(f"2026-12-16T{clock}:00+08:00")
    assert pipeline.tick(tmp_path, at, COMMIT) == "outside Beijing daytime"
    assert not list(tmp_path.iterdir())


def test_daytime_start_and_catch_up(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(pipeline, "collect", lambda folder, cache: started.append(folder.name))
    for when in ("2026-12-16T10:30:00+08:00", "2026-12-17T16:30:00+08:00"):
        pipeline.tick(tmp_path, datetime.fromisoformat(when), COMMIT)
    assert started == ["20261216", "20261216"]


def test_raw_integrity_and_minimum():
    data = json.dumps(snapshot()).encode()
    assert batch.check_batch(data, batch.digest(data), "20261201", COMMIT) == snapshot()
    for content, sha, cycle, producer in [(data + b" ", batch.digest(data), "20261201", COMMIT),
                                          (data, batch.digest(data), "20261216", COMMIT),
                                          (data, batch.digest(data), "20261201", "b" * 40)]:
        with pytest.raises(ValueError):
            batch.check_batch(content, sha, cycle, producer)
    for bad in [rows()[:49], rows("JD"), rows()[:49] + rows()[:1],
                rows()[:49] + [dict(rows()[-1], atomic_source_names=["JD", "ZOL"])]]:
        with pytest.raises(ValueError):
            batch.check_rows("ZOL", bad)


def test_proxy_fails_closed():
    cfg = {"mode": "rule", "mixed-port": collect.MIXED_PORT}
    rules = [{"type": "Match", "proxy": "CRAWL"}]
    group = {"type": "LoadBalance", "emptyFallback": "REJECT", "all": ["a", "b"]}
    pool = {"proxies": [{"name": n, "type": "Vless", "alive": True, "history": [{"delay": 150}]} for n in group["all"]]}
    assert collect.validate_live(cfg, rules, group, pool) == 2
    for args in [(dict(cfg, mode="direct"), rules, group, pool), (cfg, [], group, pool),
                 (cfg, rules, dict(group, emptyFallback="DIRECT"), pool),
                 (cfg, rules, dict(group, all=["a", "b", "DIRECT"]), pool),
                 (cfg, rules, group, {"proxies": pool["proxies"][:1]})]:
        with pytest.raises(collect.ProxyError):
            collect.validate_live(*args)
    with collect.session_for("https://www.jd.com/") as session:
        assert not session.trust_env and session.headers["Connection"] == "close"
        assert session.proxies == {"http": collect.PROXY, "https": collect.PROXY}
    pool["proxies"][0]["history"] = []
    with pytest.raises(collect.ProxyError):
        collect.validate_live(cfg, rules, group, pool)


def test_subscription_pool_requires_distinct_real_nodes_and_no_fallback():
    cfg = aws_mihomo.config()
    assert not cfg["allow-lan"] and cfg["rules"] == ["MATCH,CRAWL"]
    assert cfg["proxy-groups"] == [{"name": "CRAWL", "type": "load-balance",
                                    "strategy": "round-robin", "empty-fallback": "REJECT",
                                    "use": ["crawler-nodes"]}]
    node = dict(name="private-name", server="one.invalid", port=443, type="vless")
    unsafe = [node, dict(node, name="copy"), dict(node, server="two.invalid", type="direct"),
              dict(node, server="three.invalid", **{"dialer-proxy": "DIRECT"})]
    with pytest.raises(ValueError):
        aws_mihomo.select_nodes(unsafe)
    chosen = aws_mihomo.select_nodes(unsafe + [dict(node, server="two.invalid", name="other")])
    assert len(chosen) == 2
    assert [entry["name"] for entry in chosen] == ["route1", "route2"]


def test_distinct_producer_is_bound_to_carried_bytes():
    data = snapshot()
    original = json.dumps(data["sources"]["ZOL"], **batch.ENCODING).encode()
    data["carried"] = {"ZOL": {"commit": "b" * 40, "sha256": batch.digest(original)}}

    def verify_snapshot():
        raw = json.dumps(data).encode()
        return batch.check_batch(raw, batch.digest(raw), data["period"], COMMIT)

    assert batch.lineage(verify_snapshot(), "a" * 64)["sourceCommits"]["ZOL"] == "b" * 40
    data["sources"]["ZOL"][0]["title"] = "tampered"
    with pytest.raises(ValueError, match="source capture"):
        verify_snapshot()


def test_proxy_cleanup_on_worker_failure(monkeypatch, tmp_path):
    commands = []
    monkeypatch.setattr(pipeline.subprocess, "run", lambda cmd, **kw: commands.append(cmd))
    monkeypatch.setattr(pipeline, "check_live", lambda: 3)

    def fail(*args):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(pipeline, "isolated_worker", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        pipeline.collect(tmp_path, tmp_path / "accepted.json")
    assert commands == [["systemctl", op, aws_mihomo.UNIT] for op in ("start", "stop")]


def test_incremental_refresh():
    previous = rows()[0]
    card = {k: previous[k] for k in ("title", "source", "source_product_id", "source_url")}
    updated = collect.reuse(dict(card, price=99, source_rank=7), previous, NOW + timedelta(days=15))
    assert (updated["price"], updated["source_rank"], updated["fetched_at"]) == (99, 7, NOW.isoformat())
    for field in card:
        assert collect.reuse(dict(card, **{field: "changed"}), previous, NOW) is None
    assert collect.reuse(card, previous, NOW + timedelta(days=31)) is None
    assert collect.reuse(card, dict(previous, crawl_warning="unavailable"), NOW) is None


def test_dispatch_intent_survives_lost_response(monkeypatch):
    state = {"origin": batch.lineage(snapshot(), "b" * 64), "draft": 12, "consumer": "c" * 40}
    calls = []

    def request(path, **kwargs):
        calls.append(path)
        if path == "git/branches/main":
            return {"commit": {"sha": state["consumer"]}}
        if path == "build/start":
            assert kwargs["body"]["sha"] == state["consumer"]
            assert kwargs["body"]["env"]["AWS_PRODUCER_SHA"] == COMMIT
            raise TimeoutError()
        if path == "build/logs":
            return {"data": []}

    monkeypatch.setattr(pipeline, "cnb", request)
    with pytest.raises(TimeoutError):
        pipeline.processing(state, lambda: None)
    with pytest.raises(ValueError, match="redispatch"):
        pipeline.processing(state, lambda: None)
    assert calls.count("build/start") == 1


def test_bounded_failures(monkeypatch, tmp_path):
    state = {"runs": [{"failed": True}] * 3, "origin": {"producer": COMMIT}}
    assert pipeline.processing(state, lambda: None) == "quarantined"
    monkeypatch.setattr(pipeline, "collect", lambda *_: None)
    for now in (NOW, NOW + timedelta(days=15)):
        assert pipeline.tick(tmp_path, now, COMMIT) == "retry"
        assert pipeline.tick(tmp_path, now, COMMIT) == "quarantined"
    with pytest.raises(RuntimeError, match="circuit open"):
        pipeline.tick(tmp_path, NOW + timedelta(days=31), COMMIT)
    assert not (tmp_path / "accepted.json").exists()


def test_mirror_recovery_does_not_reprocess_or_accept_stale_data(monkeypatch, tmp_path):
    data = snapshot()
    folder = tmp_path / data["period"]
    folder.mkdir()
    path = folder / batch.ASSET
    batch.atomic(path, data)
    origin = batch.lineage(data, batch.digest(path.read_bytes()))
    state = {"period": data["period"], "started": data["started"], "commit": COMMIT, "draft": 12,
             "origin": origin, "consumer": "b" * 40, "runs": [{"sn": "old", "failed": True}]}
    batch.atomic(tmp_path / "state.json", state)
    stages = [{"name": name, "status": "success"} for name in
              ("获取线上发布基线", "校验AWS批次并合并审计发布", "发布到Cloudflare Pages")]
    stages.append({"name": "发布到Codeberg Pages", "status": "error"})
    result = {"status": "error", "pipelinesStatus": {"job": {"stages": stages}}}
    monkeypatch.setattr(pipeline, "build_status", lambda *_: result)
    monkeypatch.setattr(pipeline, "processing", lambda *_: pytest.fail("redispatched"))
    monkeypatch.setattr(pipeline, "quota_available", lambda: False)
    monkeypatch.setattr(pipeline, "readback", lambda *_: pytest.fail("stale"))
    with pytest.raises(pytest.fail.Exception):
        pipeline.tick(tmp_path, NOW, "c" * 40)
    assert not (tmp_path / "accepted.json").exists()
    monkeypatch.setattr(pipeline, "readback", lambda *_: None)
    assert pipeline.tick(tmp_path, NOW, "c" * 40) == "accepted"
    receipt = json.loads((folder / "receipt.json").read_bytes())
    assert receipt["codeberg"]["status"] == "quota_blocked"
    assert receipt["origin"] == origin and receipt["reconciled_primary_from"] == "old"
    stages[1]["status"] = "error"
    assert not pipeline.mirror_only_failure(result)


def test_mirror_after_quota_recovery_dispatches_only_exact_archive(monkeypatch):
    state = {"origin": batch.lineage(snapshot(), "b" * 64)}
    calls = []

    def request(path, **kwargs):
        if path == "git/branches/main":
            return {"commit": {"sha": COMMIT}}
        calls.append(kwargs["body"]["env"])
        return {"success": True, "sn": "new"}

    monkeypatch.setattr(pipeline, "cnb", request)
    monkeypatch.setattr(pipeline, "quota_available", lambda: False)
    pipeline.mirror_tick(state, NOW, lambda: None)
    monkeypatch.setattr(pipeline, "quota_available", lambda: True)
    pipeline.mirror_tick(state, NOW, lambda: None)
    assert not calls
    pipeline.mirror_tick(state, NOW + timedelta(days=1), lambda: None)
    assert calls == [{"AWS_CODEBERG_TAG": "cnb-data-aws-raw-20261201-" + "b" * 16}]
    monkeypatch.setattr(pipeline, "build_status", lambda *_: {"status": "success"})
    reads = []
    monkeypatch.setattr(pipeline, "readback", lambda origin, sites: reads.append(sites))
    pipeline.mirror_tick(state, NOW + timedelta(days=1), lambda: None)
    assert reads == [("nbs3.jiucai.eu.org",)]
    assert state["codeberg"]["status"] == "verified"


def test_accepted_only_after_readback(monkeypatch, tmp_path):
    collected = []

    def produce(folder, cache):
        collected.append(folder)
        for source in batch.HOSTS:
            batch.atomic(folder / (source + ".json"), rows(source))

    class Api:
        def __init__(self, *args):
            pass

        def request(self, *args):
            return {"sha": COMMIT, "commit": {"tree": {"sha": "b" * 40}}}

    monkeypatch.setattr(pipeline, "collect", produce)
    monkeypatch.setattr(pipeline.subprocess, "check_output", lambda *a, **k: "placeholder")
    monkeypatch.setattr(pipeline, "GitHub", Api)
    monkeypatch.setattr(pipeline, "quota_available", lambda: False)
    monkeypatch.setattr(pipeline, "cnb", lambda *a: {"commit": Api().request()})
    monkeypatch.setattr(pipeline, "upload", lambda *a: 3)
    monkeypatch.setattr(pipeline, "processing", lambda *a: "verify")
    monkeypatch.setattr(pipeline, "readback", lambda *a: pytest.fail("stale"))
    with pytest.raises(pytest.fail.Exception):
        pipeline.tick(tmp_path, NOW, COMMIT)
    assert not (tmp_path / "accepted.json").exists()
    monkeypatch.setattr(pipeline, "readback", lambda *a: None)
    assert pipeline.tick(tmp_path, NOW, COMMIT) == "accepted"
    assert pipeline.tick(tmp_path, NOW, COMMIT) == "accepted"
    assert len(collected) == 1
    assert set(json.loads((tmp_path / "accepted.json").read_bytes())) == set(batch.HOSTS)


@pytest.mark.parametrize("patch", [{"cpu": "i3-10110U"}, {"cpu": "N100"}, {"cpu": ""},
                                   {"numeric_keypad": None}, {"keyboard_backlight": False},
                                   {"evidence": {"numeric_keypad": "类目弱证据"}}])
def test_no_preset_or_source_count_exemption(patch):
    item = {**rows()[0], "cpu_voltage_type": "standard_performance",
            "atomic_source_names": ["ZOL", "PConline"], **patch}
    assert not meets_publish_requirements(item)[0]
    assert not merge_records([item])[0]


def test_conflicting_configurations_do_not_exchange_evidence():
    row = rows()[0]
    result, rejected = merge_records([dict(row, memory_gb=16, numeric_keypad=None),
                                      dict(row, memory_gb=32, keyboard_backlight=None)])
    assert not result and len(rejected) == 2
    result, _ = merge_records([dict(row, gpu="RTX 5060"), dict(row, gpu="RTX 5090")])
    assert len(result) == 2


def test_preserve_links_only_on_exact_sku_and_guard_absolute_count(tmp_path, monkeypatch):
    current = build_payload(*merge_records(rows()[:1]))
    old = dict(current["items"][0], numeric_keypad=None, atomic_source_names=["JD", "ZOL"],
               source_urls={"JD": "https://item.jd.com/1", "ZOL": rows()[0]["source_url"]})
    baseline = {"items": [old, rows()[1]]}
    kept = preserve(current, baseline)
    assert kept["count"] == 2 and kept["items"][0]["atomic_source_names"] == ["JD", "ZOL"]
    for key, payload in (("old", baseline), ("new", current)):
        (tmp_path / key).write_text(json.dumps(payload))
    monkeypatch.setattr(sys, "argv", ["verify", "--baseline", str(tmp_path / "old"),
                                     "--candidate", str(tmp_path / "new")])
    assert verify() != 0
