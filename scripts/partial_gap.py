"""Recover completed sources only after a separately proven failed pool preflight."""
from datetime import datetime
import json
import re
import subprocess

from scripts.aws_batch import BEIJING, ENCODING, GAP_START, HOSTS, MAX_BYTES, MAX_ROWS, check_rows, digest
from scripts import processor_routes as routes


def _journal(start, end):
    fields = "MESSAGE,INVOCATION_ID,UNIT,JOB_TYPE,JOB_RESULT,_SYSTEMD_INVOCATION_ID,_UID,_PID,_COMM,_SYSTEMD_UNIT"
    raw = subprocess.check_output([
        "journalctl", "--no-pager", "-u", "crawl-laptops.service", "-o", "json", "-n", "320",
        "--output-fields="+fields, "--since", f"@{int(start)}", "--until", f"@{int(end)}"], timeout=10)
    return map(json.loads,raw.splitlines())


def _events(records, marker, reservation):
    service = "crawl-laptops.service"
    runs = {}
    for event in records:
        if event.get("_UID") != "0":
            continue
        stamp = int(event["__REALTIME_TIMESTAMP"])/1_000_000
        if event.get("_PID")=="1" and event.get("UNIT")==service and event.get("JOB_TYPE")=="start":
            key = event.get("INVOCATION_ID")
            action = event.get("JOB_RESULT") or "begin"
        elif event.get("_COMM")=="python3" and event.get("_SYSTEMD_UNIT")==service:
            key = event.get("_SYSTEMD_INVOCATION_ID")
            message = event.get("MESSAGE","")
            if message == "PoolNotReady: fresh Mihomo pool did not become healthy":
                action = "pool_failed"
            elif re.fullmatch(r"verified subscription routes [0-9]+",message):
                action = "ready"
            elif message == "laptop batch retry":
                action = "retry"
            else:
                continue
        else:
            continue
        if key and re.fullmatch("[a-f0-9]{32}",key):
            runs.setdefault(key,{}).setdefault(action,stamp)
    good = [r for r in runs.values() if set(r)=={"begin","ready","retry","done"}
            and r["begin"]<=r["ready"]<=marker<=r["retry"]<=r["done"]<reservation]
    failed = [r for r in runs.values() if set(r)=={"begin","pool_failed","failed"}
              and r["begin"]<=reservation<=r["pool_failed"]<=r["failed"]]
    if len(good)!=1 or len(failed)!=1 or good[0]["done"]>=failed[0]["begin"]:
        raise ValueError("cannot prove separate completed collection and preflight failure")
    return good[0]["retry"], failed[0]["failed"]


def verified_partial(folder, state, now):
    """No new attempt. Bind original bytes and their producer before sealing."""
    required = {"period","commit","started","attempts","completed_attempt","baseline_sha256"}
    if (not required <= state.keys() <= required | {"pool_failures"}
            or state["attempts"]!=2 or state["completed_attempt"]!=1
            or not re.fullmatch("[a-f0-9]{40}", state["commit"])
            or folder.name!=state["period"] or now.strftime("%Y%m%d")!=folder.name
            or folder.is_symlink() or now.tzinfo is None):
        raise ValueError("not a same-day partial gap")
    start=datetime.fromisoformat(state["started"])
    if start.tzinfo is None:
        raise ValueError("missing timezone")
    local=start.astimezone(BEIJING)
    if local.strftime("%Y%m%d")!=folder.name or not GAP_START <= (local.hour,local.minute) <= (15,30):
        raise ValueError("unexpected original window")
    names={"worker-started.json","state.json","peer-targets.json","target-digest.json"}
    if (folder/"manufacturer.json").is_file():
        names.add("manufacturer.json")
    present={name for name in HOSTS if (folder/(name+".json")).is_file()}
    if (not 0<len(present)<len(HOSTS) or {p.name for p in folder.iterdir()} != names|{s+".json" for s in present}
            or any(p.is_symlink() or not p.is_file() or p.stat().st_size>MAX_BYTES for p in folder.iterdir())):
        raise ValueError("unexpected files in partial gap")
    ledger=folder/"state.json"
    if json.loads(ledger.read_bytes())!=state:
        raise ValueError("ledger changed")
    reserved=ledger.stat().st_mtime
    mark=folder/"worker-started.json"
    when=datetime.fromisoformat(json.loads(mark.read_bytes())["started"])
    if not when.tzinfo or not start<=when<now or not when.timestamp()<=mark.stat().st_mtime<reserved:
        raise ValueError("worker marker cannot belong to first attempt")
    end, failed=_events(_journal(start.timestamp()-30,now.timestamp()),when.timestamp(),reserved)
    _, assets=routes.load_baseline(folder.parent.parent/"baseline",offline=True)
    raw=routes.members(assets[routes.SITE],routes.PUBLIC)["data/latest.json"]
    targets=(folder/"peer-targets.json").read_bytes()
    proof=json.loads((folder/"target-digest.json").read_bytes())
    if (proof!={"items":digest(targets),"payload":digest(raw)} or digest(raw)!=state["baseline_sha256"]
            or digest(raw)!=json.loads(assets[routes.MANIFEST])["latestSha256"]
            or json.dumps(json.loads(raw)["items"],**ENCODING).encode()!=targets):
        raise ValueError("planning baseline mismatch")
    if "manufacturer.json" in names:
        official = folder/"manufacturer.json"
        if not when.timestamp() <= official.stat().st_mtime <= end or official.stat().st_ctime>end:
            raise ValueError("manufacturer evidence outside first attempt")
    carry={}
    for source in present:
        path=folder/(source+".json")
        data=path.read_bytes()
        rows=json.loads(data)
        check_rows(source,rows)
        if (len(rows)>MAX_ROWS or json.dumps(rows,**ENCODING).encode()!=data
                or not when.timestamp()<=path.stat().st_mtime<=end
                or not when.timestamp()<=path.stat().st_ctime<=end):
            raise ValueError("unbound source file")
        for row in rows:
            fetched=datetime.fromisoformat(row["fetched_at"])
            if (not fetched.tzinfo or not when<=fetched or fetched.timestamp()>end
                    or row.get("cache_fallback")):
                raise ValueError("source outside original collection")
        carry[source]={"commit":state["commit"],"sha256":digest(data)}
    return {"carried":carry, "failed_preflight_at":failed}
