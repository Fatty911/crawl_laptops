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
