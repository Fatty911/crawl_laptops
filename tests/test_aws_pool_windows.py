"""Health failures must never authorize replaying any partial or sealed batch."""
from datetime import datetime, timezone
import json

import pytest

from scripts import aws_batch as batch, aws_mihomo as pool, aws_pipeline as pipeline

DAY = "20261228"
NOW = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
OLD, NEW = "a"*40, "b"*40


@pytest.mark.parametrize("n", [2, 47, 48, 49, 91, 96, 97, 153])
def test_rotate_over_unique_endpoints(n):
    nodes = [dict(name=f"original-{i}", server="example.invalid", port=1024+i, type="vless")
             for i in range(n)]
    groups = (n+47)//48
    seen = set()
    for i in range(groups):
        subset = pool.select_nodes(nodes+[dict(nodes[0], name="duplicate")], i)
        assert 2 <= len(subset) <= 48
        ports = {n["port"] for n in subset}
        assert len(ports) == len(subset)
        if n == 91:
            assert not seen.intersection(ports)
        seen.update(ports)
        assert [n["name"] for n in subset] == [f"route{k+1}" for k in range(len(subset))]
    assert len(seen) == n
    assert pool.select_nodes(nodes) == pool.select_nodes(nodes, groups)
    with pytest.raises(ValueError):
        pool.select_nodes(nodes, -1)


def test_repartition_after_both_windows_without_reusing_health():
    nodes = [dict(name=str(i), server=f"host-{i}.invalid", port=443,
                  type="vless" if i < 48 else "hysteria2") for i in range(91)]
    first, second, third = [pool.select_nodes(nodes, i) for i in range(3)]
    assert [len(group) for group in (first, second, third)] == [48, 43, 48]
    assert {n["server"] for n in first}.isdisjoint({n["server"] for n in second})
    successes = {next(n["server"] for n in group if n["type"] == "vless") for group in (first, second)}
    assert len(successes) == 2
    assert successes <= {n["server"] for n in third}
    assert all(n["type"] == "vless" and "alive" not in n for n in third)
    # A different subscription may have another predominant protocol.
    other = [dict(n, type="ss" if n["type"] == "vless" else "vless") for n in nodes]
    assert all(n["type"] == "ss" for n in pool.select_nodes(other, 2))


def plan(tmp_path, monkeypatch, legacy=True):
    folder = tmp_path/"gaps"/DAY
    folder.mkdir(parents=True)
    items = [{"id": i} for i in range(54)]
    raw = json.dumps({"items": items}).encode()
    sha = batch.digest(raw)
    batch.atomic(folder/"peer-targets.json", items)
    batch.atomic(folder/"target-digest.json", dict(items=batch.digest((folder/"peer-targets.json").read_bytes()),
                                                   payload=sha))
    routes = pipeline.routes
    monkeypatch.setattr(routes, "load_baseline", lambda cache, offline: {
        True:("verified", {routes.MANIFEST:json.dumps({"latestSha256":sha}).encode(), routes.SITE:b"site"})
    }[offline])
    monkeypatch.setattr(routes, "members", lambda *args: {"data/latest.json":raw})
    if legacy:
        batch.atomic(folder/"state.json", dict(commit=OLD, period=DAY, started="2026-12-28T00:32:43Z",
                                               attempts=1, baseline_sha256=sha))
    monkeypatch.setattr(pipeline.time, "sleep", lambda _: None)
    return folder


def ledger(folder):
    return json.loads((folder/"state.json").read_bytes())


def observe_starts(monkeypatch, root):
    windows = []
    def systemctl(args, **kwargs):
        assert args[0] == "systemctl" and args[2] == pool.UNIT
        if args[1] == "start":
            windows.append(json.loads((root/pool.WINDOW.name).read_bytes()))
    monkeypatch.setattr(pipeline.subprocess, "run", systemctl)
    return windows


def test_resumes_only_second_attempt_under_real_new_version(tmp_path, monkeypatch):
    folder = plan(tmp_path, monkeypatch)
    monkeypatch.setattr(pipeline, "previous_pool_failure", lambda started: True)
    windows = observe_starts(monkeypatch, tmp_path)
    monkeypatch.setattr(pipeline, "check_live", lambda: 2)
    starts = []
    monkeypatch.setattr(pipeline, "isolated_worker", lambda *args: starts.append(args))
    # Empty output after a real worker has run must still exhaust this attempt.
    assert pipeline.tick(folder, NOW, NEW, gap=True) == "quarantined"
    state = ledger(folder)
    assert len(starts) == 1 and windows == [1]
    assert state["commit"] == NEW and state["empty_attempt_commit"] == OLD
    assert state["started"] == "2026-12-28T00:32:43Z" and state["attempts"] == 2
    assert not (tmp_path/pool.WINDOW.name).exists()


@pytest.mark.parametrize("residue", ["JD.json", "ZOL.json", "PConline.tmp", "rankings.json",
                                     "receipt.json", "input.zip", "target-digest.json", "peer-targets.json",
                                     "worker-started.json"])
def test_refuse_other_version_on_residue_or_corruption(tmp_path, monkeypatch, residue):
    folder = plan(tmp_path, monkeypatch)
    before = (folder/"state.json").read_bytes()
    (folder/residue).write_bytes(b"{}")
    monkeypatch.setattr(pipeline, "collect", lambda *a, **k: pytest.fail("replayed"))
    with pytest.raises((ValueError, KeyError)):
        pipeline.tick(folder, NOW, NEW, gap=True)
    assert (folder/"state.json").read_bytes() == before


def test_health_failure_uses_own_bound_and_no_workers(tmp_path, monkeypatch):
    folder = plan(tmp_path, monkeypatch, legacy=False)
    windows = observe_starts(monkeypatch, tmp_path)
    def failure():
        raise pipeline.ProxyError("not ready")
    monkeypatch.setattr(pipeline, "check_live", failure)
    monkeypatch.setattr(pipeline, "isolated_worker", lambda *a: pytest.fail("no healthy pool"))
    for i in (1, 2):
        assert pipeline.tick(folder, NOW, NEW, gap=True) == "retry"
        assert ledger(folder)["pool_failures"] == i and ledger(folder)["attempts"] == 0
    assert pipeline.tick(folder, NOW, NEW, gap=True) == "quarantined"
    assert pipeline.tick(folder, NOW, NEW, gap=True) == "quarantined"
    assert windows == [0, 1, 2] and not (tmp_path/pool.WINDOW.name).exists()
    assert ledger(folder)["attempts"] == 0


def test_worker_error_still_consumes_attempt(tmp_path, monkeypatch):
    folder = plan(tmp_path, monkeypatch, legacy=False)
    observe_starts(monkeypatch, tmp_path)
    monkeypatch.setattr(pipeline, "check_live", lambda: 3)
    def fail(*args):
        raise pipeline.ProxyError("mid-collection")
    monkeypatch.setattr(pipeline, "isolated_worker", fail)
    with pytest.raises(pipeline.ProxyError, match="mid-collection"):
        pipeline.tick(folder, NOW, NEW, gap=True)
    assert ledger(folder)["attempts"] == 1 and "pool_failures" not in ledger(folder)
    assert (folder/"worker-started.json").is_file()
    with pytest.raises(ValueError, match="frozen batch"):
        pipeline.tick(folder, NOW, OLD, gap=True)


@pytest.mark.parametrize("broken", ["timeout", "exit", "both"])
def test_pool_start_fails_before_any_real_attempt(tmp_path, monkeypatch, broken):
    folder = plan(tmp_path, monkeypatch, legacy=False)
    commands = []
    def run(args, **kwargs):
        commands.append(args[1])
        if broken == "timeout":
            if args[1] == "start":
                raise pipeline.subprocess.TimeoutExpired(args, 750)
        elif args[1] == "start" or broken == "both":
            raise pipeline.subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(pipeline.subprocess, "run", run)
    monkeypatch.setattr(pipeline, "isolated_worker", lambda *a: pytest.fail("worker ran"))
    assert pipeline.tick(folder, NOW, NEW, gap=True) == "retry"
    assert commands == ["start", "stop"]
    assert ledger(folder)["attempts"] == 0 and ledger(folder)["pool_failures"] == 1
    assert not (tmp_path/pool.WINDOW.name).exists()


def test_legacy_plan_requires_the_same_failed_service_invocation(tmp_path, monkeypatch):
    folder = plan(tmp_path, monkeypatch)
    t = datetime.fromisoformat(ledger(folder)["started"]).timestamp()
    key, unit = "3"*32, "crawl-laptops.service"
    def event(delta, **kwargs):
        return dict(_UID="0", __REALTIME_TIMESTAMP=str(int((t+delta)*1000000)), **kwargs)
    start = event(-1, _PID="1", UNIT=unit, JOB_TYPE="start", INVOCATION_ID=key)
    error = event(63, _SYSTEMD_UNIT=unit, _COMM="python3", _SYSTEMD_INVOCATION_ID=key,
                  MESSAGE="scripts.aws_collect.ProxyError: fresh Mihomo pool did not become healthy")
    end = event(64, _PID="1", UNIT=unit, JOB_TYPE="start", JOB_RESULT="failed", INVOCATION_ID=key)
    events = [start, error, end]
    monkeypatch.setattr(pipeline.subprocess, "check_output",
                        lambda *a, **k: b"\n".join(json.dumps(e).encode() for e in events))
    assert pipeline.uncollected_gap(folder, ledger(folder), NOW.astimezone(batch.BEIJING))
    for other in (dict(error, _UID="1000"), dict(error, MESSAGE="worker failed"),
                  dict(error, _SYSTEMD_INVOCATION_ID="7"*32)):
        events[1] = other
        with pytest.raises(ValueError, match="frozen batch"):
            pipeline.tick(folder, NOW, NEW, gap=True)


@pytest.mark.parametrize("legacy", [True, False])
def test_pool_preflight_upgrade_retains_counters_plan_and_old_refs(tmp_path, monkeypatch, legacy):
    folder = plan(tmp_path, monkeypatch)
    previous = ledger(folder)
    controller = "c"*40
    progress = dict(previous, attempts=int(legacy), pool_failures=1, commit=controller)
    if legacy:
        progress["empty_attempt_commit"] = OLD
    batch.atomic(folder/"state.json", progress)
    monkeypatch.setattr(pipeline, "previous_pool_failure", lambda started: legacy)
    monkeypatch.setattr(pipeline, "deferred_pool_proof", lambda start, now, count: count == 1)
    windows = observe_starts(monkeypatch, tmp_path)
    def failure():
        raise pipeline.ProxyError("not ready")
    monkeypatch.setattr(pipeline, "check_live", failure)
    monkeypatch.setattr(pipeline, "isolated_worker", lambda *a: pytest.fail("worker started"))
    assert pipeline.tick(folder, NOW, NEW, gap=True) == "retry"
    assert windows == [1+int(legacy)]
    assert ledger(folder) == dict(progress, pool_predecessors=[controller], pool_failures=2, commit=NEW)


def test_no_rebinding_with_an_incomplete_or_used_plan(tmp_path, monkeypatch):
    folder = plan(tmp_path, monkeypatch)
    monkeypatch.setattr(pipeline, "previous_pool_failure", lambda started: True)
    monkeypatch.setattr(pipeline, "deferred_pool_proof", lambda *args: True)
    now = NOW.astimezone(batch.BEIJING)
    s = dict(ledger(folder), pool_failures=1, empty_attempt_commit="c"*40)
    assert pipeline.uncollected_gap(folder, s, now)
    for patch in ({"pool_failures":3}, {"attempts":2}, {"pool_failures":True}, {"phase":"accepted"},
                  {"handoff":{}}, {"pool_predecessors":["d"*40]}, {"completed_attempt":1}):
        assert not pipeline.uncollected_gap(folder, dict(s, **patch), now)
    (folder/"worker-started.json").write_bytes(b"{}")
    assert not pipeline.uncollected_gap(folder, s, now)


def test_deferred_readiness_must_have_distinct_ordered_invocations(monkeypatch):
    start = datetime.fromisoformat("2026-12-28T00:32:43Z")
    def entry(n):
        return dict(_UID="0", _COMM="python3", _SYSTEMD_UNIT="crawl-laptops.service",
                    __REALTIME_TIMESTAMP=str(int((start.timestamp()+n*900)*1000000)),
                    _SYSTEMD_INVOCATION_ID=str(n)*32, MESSAGE=f"gap pool unavailable before collection {n}")
    events = [entry(1), entry(2)]
    monkeypatch.setattr(pipeline.subprocess, "check_output",
                        lambda *a, **k: b"\n".join(json.dumps(e).encode() for e in events))
    assert pipeline.deferred_pool_proof(start, NOW, 2)
    assert not pipeline.deferred_pool_proof(start, NOW, 1)
    for bad in (dict(entry(2), _UID="1000"), dict(entry(2), _SYSTEMD_INVOCATION_ID="1"*32), entry(3)):
        events[1] = bad
        assert not pipeline.deferred_pool_proof(start, NOW, 2)


def test_prestart_consumes_only_private_index(tmp_path, monkeypatch):
    monkeypatch.setattr(pool, "POOL", tmp_path)
    monkeypatch.setattr(pool, "WINDOW", tmp_path/"window.json")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    (tmp_path/"subscriptions").write_text("https://example.invalid/sub")
    batch.atomic(pool.WINDOW, 1)
    nodes = [dict(name=str(i), port=2000+i, server="example.invalid", type="vless") for i in range(91)]
    monkeypatch.setattr(pool, "parse_nodes", lambda *args: nodes)
    pool.main()
    assert json.loads((tmp_path/"provider.yaml").read_bytes())["proxies"] == pool.select_nodes(nodes, 1)
    assert json.loads((tmp_path/"config.yaml").read_bytes()) == pool.config()
