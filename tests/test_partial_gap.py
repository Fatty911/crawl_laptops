"""A failed standby connection cannot invalidate an earlier successful source."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from scripts import aws_pipeline as pipeline, aws_batch as b, partial_gap as pg

SERVICE = "crawl-laptops.service"
DAY = "20261229"
NOW = datetime(2026,12,29,4,tzinfo=timezone.utc)
OLD, NEW = "a"*40, "b"*40


def events():
    def event(run, stamp, key):
        identity = str(run)*32
        base = dict(_UID="0", __REALTIME_TIMESTAMP=str(int(stamp*1000000)))
        if key in ("begin","done","failed"):
            result = {} if key=="begin" else {"JOB_RESULT":key}
            return dict(base,_PID="1",UNIT=SERVICE,JOB_TYPE="start",INVOCATION_ID=identity,**result)
        return dict(base,_SYSTEMD_UNIT=SERVICE,_SYSTEMD_INVOCATION_ID=identity,_COMM="python3",MESSAGE=key)
    return [event(1,1,"begin"),event(1,3,"verified subscription routes 3"),
            event(1,6,"laptop batch retry"),event(1,7,"done"),event(2,8,"begin"),
            event(2,10,"PoolNotReady: fresh Mihomo pool did not become healthy"),event(2,11,"failed")]


def test_journal_must_prove_distinct_invocations_without_second_worker():
    logs=events()
    assert pg._events(logs,4,9)==(6,11)
    for i in range(len(logs)):
        with pytest.raises(ValueError):
            pg._events(logs[:i]+logs[i+1:],4,9)
    for bad in (logs+[dict(logs[1],_SYSTEMD_INVOCATION_ID="2"*32)],
                [dict(e,_UID="123") for e in logs]):
        with pytest.raises(ValueError):
            pg._events(bad,4,9)
    with pytest.raises(ValueError):
        pg._events(logs,9,10)


def setup_plan(root, monkeypatch):
    folder=root/"gaps"/DAY
    folder.mkdir(parents=True)
    raw=json.dumps({"items":[{"n":n} for n in range(50)]}).encode()
    b.atomic(folder/"peer-targets.json",json.loads(raw)["items"])
    b.atomic(folder/"target-digest.json",dict(items=b.digest((folder/"peer-targets.json").read_bytes()),payload=b.digest(raw)))
    b.atomic(folder/"worker-started.json",dict(started=(NOW-timedelta(minutes=29)).isoformat()))
    rows=[dict(source="ZOL",atomic_source_names=["ZOL"],source_rank=n,source_product_id=str(n),
               title=f"Notebook {n}",source_url=f"https://detail.zol.com.cn/notebook/index{n}.shtml",
               fetched_at=(NOW-timedelta(minutes=17)).isoformat(),gap_target=True) for n in range(1,51)]
    b.atomic(folder/"ZOL.json",rows)
    s=dict(period=DAY,commit=OLD,started=(NOW-timedelta(minutes=40)).isoformat(),attempts=2,
           completed_attempt=1,baseline_sha256=b.digest(raw))
    b.atomic(folder/"state.json",s)
    real_stat=Path.stat
    def stat(p,**kwargs):
        result=real_stat(p,**kwargs)
        if p.parent==folder:
            stamp=NOW.timestamp()-{"state.json":100,"worker-started.json":1700}.get(p.name,500)
            from types import SimpleNamespace
            return SimpleNamespace(st_mode=result.st_mode,st_size=result.st_size,st_mtime=stamp,st_ctime=stamp)
        return result
    monkeypatch.setattr(Path,"stat",stat)
    monkeypatch.setattr(pg,"_journal",lambda *a:events())
    monkeypatch.setattr(pg,"_events",lambda *a:(NOW.timestamp()-200,NOW.timestamp()-40))
    monkeypatch.setattr(pg.routes,"load_baseline",lambda *a,**k:("checked",{
        pg.routes.SITE:b"site",pg.routes.MANIFEST:json.dumps({"latestSha256":b.digest(raw)}).encode()}))
    monkeypatch.setattr(pg.routes,"members",lambda *a:{"data/latest.json":raw})
    return folder,s


def test_no_new_crawl_and_real_source_commit_survives_recovery(tmp_path,monkeypatch):
    folder,s=setup_plan(tmp_path,monkeypatch)
    orig=(folder/"ZOL.json").read_bytes()
    monkeypatch.setattr(pipeline,"collect",lambda *a,**k:pytest.fail("collection repeated"))
    def hosted(folder,state,save):
        save()
        return "pending"
    monkeypatch.setattr(pipeline,"hosted_delivery",hosted)
    assert pipeline.tick(folder,NOW,NEW,gap=True)=="pending"
    assert (folder/"ZOL.json").read_bytes()==orig
    assert pipeline.tick(folder,NOW,NEW,gap=True)=="pending"
    state=json.loads((folder/"state.json").read_bytes())
    assert state["attempts"]==2 and state["completed_attempt"]==1
    assert state["origin"]["sourceCommits"]=={"ZOL":OLD}
    assert state["origin"]["counts"]=={"ZOL":50}
    assert state["origin"]["failed"]==["JD","PConline"]
    assert state["carried"]["ZOL"]["sha256"]==b.digest(orig)


@pytest.mark.parametrize("file", ["ZOL.json","JD.tmp","receipt.json","rankings.json",
                                   "input.zip","target-digest.json","worker-started.json"])
def test_refuse_corruption_or_handoff_artifacts(tmp_path,monkeypatch,file):
    folder,state=setup_plan(tmp_path,monkeypatch)
    (folder/file).write_bytes(b"invalid")
    with pytest.raises((KeyError,ValueError)):
        pg.verified_partial(folder,state,NOW.astimezone(b.BEIJING))
