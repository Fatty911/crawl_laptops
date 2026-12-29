"""Semi-monthly source-only producer. Only hosted CI performs the data processing."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time

import requests

from scripts.aws_batch import (ASSET, BEIJING, gap_slot, GAP_START, INCREMENT_START, HOSTS, REPO, SITES, ENCODING, atomic, check_batch, digest,
                               check_rows, lineage, period, tag)
from scripts import processor_routes as routes
from scripts.relay_candidate import deliver
from scripts.aws_collect import COLLECTION_SECONDS, PROBE, ProxyError, check_live
from scripts.aws_mihomo import UNIT, WINDOW
from scripts.publish_github_release import GitHub

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("/var/lib/crawl-laptops")
MIRROR = "xuerui911-mirror/crawl_laptops"
RETRIES = 2


def freeze_peer_targets(directory):
    """Fetch only the verified Pages catalogue for scheduling, never for raw records."""
    target = directory / "peer-targets.json"
    binding = directory / "target-digest.json"
    if target.exists() and binding.exists():
        proof = json.loads(binding.read_bytes())
        if digest(target.read_bytes()) != proof["items"]:
            raise ValueError("changed planning snapshot")
        return proof["payload"]
    import io
    import zipfile
    _, files = routes.load_baseline(STATE / "baseline")
    with zipfile.ZipFile(io.BytesIO(files[routes.SITE])) as archive:
        raw = archive.read("data/latest.json")
    sha = digest(raw)
    items = json.loads(raw)["items"]
    if sha != json.loads(files[routes.MANIFEST])["latestSha256"] or len(items) < 50:
        raise ValueError("no matching published target snapshot")
    atomic(target, items)
    atomic(binding, {"items": digest(target.read_bytes()), "payload": sha})
    return sha


class PoolNotReady(ProxyError):
    """Only the readiness loop, before starting any collector, may raise this."""


def start_pool(directory, cache, gap, *, offset=0):
    # ExecStartPre reads one non-secret integer while the controller holds
    # STATE/lock. Replace any interrupted launch hint, including for increments.
    hint = cache.parent / WINDOW.name
    ledger = directory / "state.json"
    state = json.loads(ledger.read_bytes()) if gap and ledger.is_file() else {}
    window = state.get("pool_failures", 0) + int("empty_attempt_commit" in state) + offset
    atomic(hint, window)
    try:
        subprocess.run(["systemctl", "start", UNIT], timeout=750, check=True)
    finally:
        hint.unlink(missing_ok=True)


def collect(directory, cache, *, gap=False):
    if not gap and cache.exists():
        try:
            freeze_peer_targets(directory)
        except (ValueError, OSError, subprocess.SubprocessError, KeyError):
            print("planning baseline unavailable, retaining accepted source hints")
    try:
        try:
            start_pool(directory, cache, gap)
        except (OSError, subprocess.SubprocessError) as exc:
            raise PoolNotReady("subscription preparation failed before worker start") from exc
        for _ in range(30):
            try:
                healthy = check_live()
                print("verified subscription routes", healthy, flush=True)
                break
            except (ProxyError, requests.RequestException):
                time.sleep(2)
        else:
            raise PoolNotReady("fresh Mihomo pool did not become healthy")
        if gap:
            # A crash from here onwards must not look like a preflight failure.
            atomic(directory / "worker-started.json", {"started": datetime.now(timezone.utc).isoformat()})
        isolated_worker(directory, cache, *([directory.name] if gap else []))
    finally:
        original = sys.exc_info()[1]
        try:
            subprocess.run(["systemctl", "stop", UNIT], timeout=45, check=True)
        except (OSError, subprocess.SubprocessError) as cleanup:
            if original is not None:
                raise original from cleanup
            raise


def isolated_worker(directory, cache, *gap_day):
    # Check the same destination outside and inside the firewall. Collection gets
    # neither the dispatch credential nor the GitHub CLI profile.
    with socket.create_connection(PROBE, timeout=5):
        pass
    subprocess.run([
        "systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--unit=crawl-laptops-worker",
        "-p", "IPAddressDeny=any", "-p", "IPAddressAllow=localhost", "-p", "MemoryMax=768M",
        "-p", f"RuntimeMaxSec={COLLECTION_SECONDS + 300}", "-p", "TasksMax=24", "-p", "UMask=0077",
        "-p", "ProtectHome=true", "-p", "ProtectSystem=strict", "-p", "NoNewPrivileges=true",
        "-p", "PrivateTmp=true",
        "-p", "InaccessiblePaths=/etc/crawl-laptops /run/crawl-laptops-mihomo/provider.yaml -/run/credentials",
        "-p", "ReadWritePaths=" + str(directory), "--working-directory=" + str(ROOT),
        sys.executable, "-B", "-m", "scripts.aws_collect", str(directory), str(cache), *gap_day,
    ], check=True)


def upload(api, path, origin):
    """Resume a private draft by exact name. Never publish raw records or overwrite assets."""
    name = tag(origin["period"], origin["sha256"])
    matches = [r for r in api.request("GET", "/releases?per_page=100") if r["tag_name"] == name]
    if not matches:
        record = api.request("POST", "/releases", {
            "name": name, "tag_name": name, "target_commitish": origin["producer"],
            "draft": True, "make_latest": "false"})
    elif len(matches) == 1:
        record = matches[0]
    else:
        raise ValueError("ambiguous draft identity")
    if not record["draft"] or record["target_commitish"] != origin["producer"]:
        raise ValueError("wrong draft or revision")
    if not record["assets"]:
        api.upload(record, ASSET, path)
    assets = api.assets(record)
    if (len(assets) != 1 or assets[0]["name"] != ASSET
            or assets[0]["digest"] != "sha256:" + origin["sha256"]
            or assets[0]["state"] != "uploaded" or assets[0]["size"] != path.stat().st_size):
        raise ValueError("uploaded batch mismatch")
    return record["id"]


def cnb(endpoint, *, body=None, params=None):
    response = requests.request("GET" if body is None else "POST",
                                f"https://api.cnb.cool/{MIRROR}/-/{endpoint}",
                                headers={"Authorization": "Bearer " + os.environ["CNB_BUILD_TOKEN"],
                                         "Accept": "application/json"},
                                params=params, json=body, allow_redirects=False, timeout=35)
    response.raise_for_status()
    return response.json()


def processing(state, save):
    """Persist intent before POST. Reconcile ambiguous responses without another POST."""
    origin = state["origin"]
    commit = state.get("consumer", origin["producer"])
    runs = state.setdefault("runs", [])
    if not runs or runs[-1].get("failed"):
        if len(runs) > RETRIES:
            return "quarantined"
        if cnb("git/branches/main")["commit"]["sha"] != commit:
            raise ValueError("CNB main has not converged to producer")
        title = f"aws-laptops {origin['period']} {origin['sha256'][:24]} {len(runs) + 1}"
        runs.append({"title": title})
        save()
        response = cnb("build/start", body={
            "branch": "main", "sha": commit, "event": "api_trigger", "title": title,
            "sync": "false", "env": {"AWS_RAW_ID": str(state["draft"]), "AWS_RAW_SHA256": origin["sha256"],
                                      "AWS_RAW_PERIOD": origin["period"], "AWS_PRODUCER_SHA": origin["producer"]}})
        if response.get("success") is True and response.get("sn"):
            runs[-1]["sn"] = response["sn"]
            save()
        return "pending"
    run = runs[-1]
    result = build_status(commit, run, save)
    if result["status"] in ("error", "failed", "cancel", "canceled"):
        run["failed"] = True
        save()
        return "quarantined" if len(runs) > RETRIES else "retry"
    if result["status"] != "success":
        return "pending"
    if not any(p["status"] == "success" and any(
            s["name"] == "线上验收" and s["status"] == "success" for s in p["stages"])
            for p in result["pipelinesStatus"].values()):
        raise ValueError("missing successful hosted readback")
    return "verify"


def build_status(commit, run, save):
    rows = cnb("build/logs", params={"sha": commit, "event": "api_trigger",
                                      "title": run["title"], "page_size": 30})["data"]
    matches = [row["sn"] for row in rows if row["title"] == run["title"] and row["sha"] == commit
               and row["event"] == "api_trigger" and row["slug"] == MIRROR
               and row["sourceRef"] in ("main", "refs/heads/main")]
    if (len(matches) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", matches[0])
            or run.get("sn", matches[0]) != matches[0]):
        raise ValueError("unconfirmed CNB dispatch, automatic redispatch blocked")
    run["sn"] = matches[0]
    save()
    return cnb("build/status/" + run["sn"])


def mirror_only_failure(result):
    """Recover a legacy combined job only when processing and primary deployment succeeded."""
    pipelines = list(result.get("pipelinesStatus", {}).values())
    if result.get("status") not in ("error", "failed") or len(pipelines) != 1:
        return False
    stages = {s["name"]: s["status"] for s in pipelines[0]["stages"]}
    return (all(stages.get(stage) == "success" for stage in (
        "获取线上发布基线", "校验AWS批次并合并审计发布", "发布到Cloudflare Pages"))
        and stages.get("发布到Codeberg Pages") in ("error", "failed"))


def github_api():
    token = subprocess.check_output(["gh", "auth", "token", "--hostname", "github.com"],
                                    text=True, timeout=15).strip()
    return GitHub(REPO, token)


def release_tag(origin):
    return "cnb-data-" + tag(origin["period"], origin["sha256"])


def readback(origin, sites=SITES):
    release = github_api().get_release(release_tag(origin))
    if (not release or release["draft"] or release["prerelease"]
            or release.get("tag_name") != release_tag(origin)):
        raise ValueError("expected published release missing")
    hashes = {a["name"]: a["digest"] for a in release["assets"] if a["state"] == "uploaded"}
    expected = None
    for site in sites:
        def read(name):
            response = requests.get(f"https://{site}/data/{name}", params={"check": time.time_ns()},
                                    headers={"Cache-Control": "no-cache"}, timeout=35, allow_redirects=False)
            if response.status_code != 200:
                raise ValueError(f"{site} unavailable")
            return response.content

        raw = read("manifest.json")
        manifest = json.loads(raw)
        if (manifest.get("aws") != origin or (expected is not None and expected != raw)
                or hashes.get("manifest.json") != "sha256:" + digest(raw)
                or hashes.get("laptops-latest.json") != "sha256:" + manifest["latestSha256"]):
            raise ValueError(f"{site} manifest mismatch")
        expected = raw
        data = read("latest.json")
        if (digest(data) != manifest["latestSha256"] or len(json.loads(data)["items"]) != manifest["rowCount"]
                or manifest["rowCount"] < 50):
            raise ValueError(f"{site} payload mismatch")
    if origin.get("kind") == "gap":
        payload = json.loads(data)
        stats = payload["pipeline"]["gap"]
        count = sum(len(item["atomic_source_names"]) >= 2 for item in payload["items"])
        if (stats["period"] != origin["period"] or stats["multi_after"] != count
                or stats["multi_before"] > count or stats["total"] != len(payload["items"])):
            raise ValueError("inconsistent live gap coverage")
        return stats


def hosted_delivery(folder, state, save):
    """Persist the input before dispatch. A worker timeout never owns publication."""
    tree, frontend = (ROOT / "TREE").read_text().strip(), (ROOT / "FRONTEND").read_text().strip()
    job, sha = routes.freeze(folder, STATE / "baseline", state["commit"], tree, frontend)
    ledger = state.setdefault("handoff", {})
    save()
    for _ in range(90):
        try:
            files = routes.advance(folder, ledger, save, job, sha, state["origin"])
        except routes.Exhausted:
            return "quarantined"
        if files is not None:
            if not deliver(folder, state, save, files, job):
                return "pending"
            # Preserve the raw draft for explicit future UI refreshes and replay.
            if "draft" not in state:
                try:
                    state["draft"] = upload(github_api(), folder / ASSET, state["origin"])
                    save()
                except routes.ERRORS:
                    print("raw draft mirror pending, frozen private input retained")
            return "verify"
        time.sleep(20)
    return "pending"


def empty_gap_plan(folder):
    """Only a plan may be present. Even an unfinished write blocks recovery."""
    names = {"state.json", "peer-targets.json", "target-digest.json"}
    return (not folder.is_symlink() and {p.name for p in folder.iterdir()} == names
            and all((folder / name).is_file() and not (folder / name).is_symlink() for name in names))


def previous_pool_failure(started):
    """Older controllers lacked a start marker. Require a matching failed systemd run."""
    unit = "crawl-laptops.service"
    stamp = int(started.timestamp())
    fields = ("MESSAGE,INVOCATION_ID,UNIT,JOB_TYPE,JOB_RESULT,_SYSTEMD_INVOCATION_ID,"
              "_UID,_PID,_COMM,_SYSTEMD_UNIT")
    data = subprocess.check_output([
        "journalctl", "--no-pager", "-o", "json", "-n", "160", "-u", unit, "--output-fields=" + fields,
        "--since", f"@{stamp - 30}", "--until", f"@{stamp + 900}"], timeout=10)
    starts, failures, exits = set(), set(), set()
    for record in map(json.loads, data.splitlines()):
        if record.get("_UID") != "0":
            continue
        ts = int(record["__REALTIME_TIMESTAMP"]) / 1_000_000
        if record.get("_PID") == "1" and record.get("UNIT") == unit and record.get("JOB_TYPE") == "start":
            key = record.get("INVOCATION_ID")
            if record.get("JOB_RESULT") == "failed" and ts >= started.timestamp():
                exits.add(key)
            elif not record.get("JOB_RESULT") and ts <= started.timestamp():
                starts.add(key)
        if (record.get("_SYSTEMD_UNIT") == unit and record.get("_COMM") == "python3"
                and ts >= started.timestamp() and record.get("MESSAGE") ==
                "scripts.aws_collect.ProxyError: fresh Mihomo pool did not become healthy"):
            failures.add(record.get("_SYSTEMD_INVOCATION_ID"))
    proof = starts & failures & exits
    return len(proof) == 1 and bool(re.fullmatch("[a-f0-9]{32}", proof.pop() or ""))


def deferred_pool_proof(started, now, count):
    """Require the readiness-only returns of this day's controller, in order."""
    unit = "crawl-laptops.service"
    data = subprocess.check_output([
        "journalctl", "--no-pager", "-o", "json", "-n", "320", "-u", unit,
        "--output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID,_UID,_COMM,_SYSTEMD_UNIT",
        "--since", f"@{int(started.timestamp())}", "--until", f"@{int(now.timestamp())}"], timeout=10)
    runs = []
    for record in map(json.loads, data.splitlines()):
        if (record.get("_UID") != "0" or record.get("_COMM") != "python3"
                or record.get("_SYSTEMD_UNIT") != unit):
            continue
        match = re.fullmatch(r"gap pool unavailable before collection ([0-9]+)", record.get("MESSAGE", ""))
        if not match or int(record["__REALTIME_TIMESTAMP"]) / 1_000_000 < started.timestamp():
            continue
        invocation = record.get("_SYSTEMD_INVOCATION_ID", "")
        if (not re.fullmatch("[a-f0-9]{32}", invocation) or invocation in runs
                or int(match[1]) != len(runs)+1):
            return False
        runs.append(invocation)
    return len(runs) == count


def uncollected_gap(folder, state, now):
    """Change controllers only for a proven pre-collection failure, never captured bytes."""
    keys = {"commit", "period", "started", "attempts", "baseline_sha256"}
    failures = state.get("pool_failures", 0)
    prior = state.get("pool_predecessors", [])
    if type(failures) is not int or not 0 <= failures < 3:
        return False
    if failures:
        keys.add("pool_failures")
        if "empty_attempt_commit" in state:
            keys.add("empty_attempt_commit")
            if not re.fullmatch("[a-f0-9]{40}", state["empty_attempt_commit"]):
                return False
        if prior:
            keys.add("pool_predecessors")
            if (not isinstance(prior, list) or len(prior) >= failures
                    or any(not re.fullmatch("[a-f0-9]{40}", ref) for ref in prior)):
                return False
    legacy = not failures or "empty_attempt_commit" in state
    if (set(state) != keys or type(state["attempts"]) is not int or state["attempts"] != int(legacy)
            or not re.fullmatch("[a-f0-9]{40}", state["commit"])
            or state["period"] != folder.name or folder.name != now.strftime("%Y%m%d")
            or (now.hour, now.minute) > (15, 30) or not empty_gap_plan(folder)):
        return False
    started = datetime.fromisoformat(state["started"])
    if not started.tzinfo or started > now:
        return False
    local = started.astimezone(BEIJING)
    if (local.strftime("%Y%m%d") != folder.name
            or not GAP_START <= (local.hour, local.minute) <= (15, 30)):
        return False
    # Recompute against the locally retained, verified Release. Never recreate
    # a missing target file or use an unrelated, newer public snapshot.
    _, assets = routes.load_baseline(folder.parent.parent / "baseline", offline=True)
    raw = routes.members(assets[routes.SITE], routes.PUBLIC)["data/latest.json"]
    sha = digest(raw)
    return (sha == state["baseline_sha256"] == json.loads(assets[routes.MANIFEST])["latestSha256"]
            and sha == freeze_peer_targets(folder)
            and json.loads((folder / "peer-targets.json").read_bytes()) == json.loads(raw)["items"]
            and (not legacy or previous_pool_failure(started))
            and (not failures or deferred_pool_proof(started, now, failures)))


def tick(directory, now, commit, *, gap=False):
    local = now.astimezone(BEIJING)
    if not (GAP_START if gap else INCREMENT_START) <= (local.hour, local.minute) < (17, 0):
        return "outside Beijing daytime"
    ledger = directory / "state.json"
    state = json.loads(ledger.read_bytes()) if ledger.exists() else {}
    cycle = local.strftime("%Y%m%d") if gap else period(now)
    if gap and (gap_slot(cycle) is None or directory.name != cycle):
        # Only previously frozen packets can be completed after their day.
        if not (state.get("period") == directory.name and gap_slot(directory.name) is not None
                and (directory / ASSET).is_file() and state.get("handoff")):
            return "outside gap campaign"
        cycle = directory.name
    if state.get("phase") in {"accepted", "quarantined", "no_candidates"}:
        if state.get("failures", 0) >= 2:
            raise RuntimeError("two failed batches, circuit open")
        if cycle <= state["period"]:
            return state["phase"]
        state = {"failures": state.get("failures", 0)}
    state.setdefault("started", now.isoformat())
    state.setdefault("period", cycle)
    state.setdefault("commit", commit)
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("invalid installed revision")
    cycle = state["period"]
    folder = directory if gap else directory / cycle
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / ASSET
    cache = (directory.parent.parent if gap else directory) / "accepted.json"
    # A frozen batch can only be reconciled against its original dispatch,
    # captured bytes and published Release, never rebound to a newer commit.
    reconcile = state.get("runs") and state["runs"][-1].get("failed") and path.exists()
    # A completed first pass can be followed by a failed subscription
    # check. Prove that the second worker never ran before using pass one.
    partial = None
    if (gap and not path.exists() and state.get("attempts")==2
            and state.get("completed_attempt")==1 and not state.get("phase")):
        from scripts.partial_gap import verified_partial
        partial = verified_partial(folder, state, local)
        state.update(partial, commit=commit)
    if gap and state["commit"] != commit and not reconcile and uncollected_gap(folder, state, local):
        if state.get("pool_failures"):
            state.setdefault("pool_predecessors", []).append(state["commit"])
        else:
            state["empty_attempt_commit"] = state["commit"]
        state["commit"] = commit
    if state["commit"] != commit and not reconcile:
        # An isolated source can be retried after a transport fix. Never relabel
        # already captured rows or replace a frozen/possibly dispatched batch.
        if (path.exists() or "origin" in state or "draft" in state or "runs" in state
                or state.get("attempts") != 1 or state.get("completed_attempt") != 1
                or "carried" in state):
            raise ValueError("frozen batch requires its installed revision")
        state["carried"] = {
            s: {"commit": state["commit"], "sha256": digest((folder / (s + ".json")).read_bytes())}
            for s in HOSTS if (folder / (s + ".json")).exists()}
        state["commit"] = commit

    def save():
        atomic(ledger, state)

    def finish(phase):
        state["phase"] = phase
        if phase == "quarantined":
            state["failures"] = state.get("failures", 0) + 1
        save()
        atomic(folder / "receipt.json", state)
        return phase

    if not path.exists():
        if gap and (local.hour, local.minute) > (15, 30):
            return "gap collection closed"
        if shutil.disk_usage(directory).free < 256 * 1024 * 1024:
            raise RuntimeError("low free space")
        if state.get("attempts", 0) < 2:
            state["attempts"] = state.get("attempts", 0) + 1
            save()
            if gap:
                baseline = freeze_peer_targets(folder)
                if state.setdefault("baseline_sha256", baseline) != baseline:
                    raise ValueError("gap baseline changed between attempts")
                save()
                try:
                    collect(folder, cache, gap=True)
                except PoolNotReady:
                    # Never retry a started worker here. This exception is
                    # specific to proxy readiness with no source files.
                    if not empty_gap_plan(folder):
                        raise
                    state["pool_failures"] = state.get("pool_failures", 0) + 1
                    print("gap pool unavailable before collection", state["pool_failures"], flush=True)
                    state["attempts"] -= 1
                    if state["pool_failures"] >= 3:
                        return finish("quarantined")
                    save()
                    return "retry"
            else:
                collect(folder, cache)
            state["completed_attempt"] = state["attempts"]
            save()
        if state.get("completed_attempt") != state["attempts"] and partial is None:
            return finish("quarantined")
        sources = {s: json.loads((folder / (s + ".json")).read_bytes())
                   for s in HOSTS if (folder / (s + ".json")).exists()}
        failed = {s: "incomplete" for s in HOSTS if s not in sources}
        if failed and state["attempts"] < 2:
            return "retry"
        if not sources:
            return finish("quarantined")
        if gap:
            state["detail_targets"] = {s: sum(r.get("gap_target") is True for r in rows)
                                       for s, rows in sources.items()}
            state["incomplete"] = sorted(failed)
            for source, rows in sources.items():
                check_rows(source, rows)
            if not any(state["detail_targets"].values()):
                return finish("no_candidates")
        if partial is not None:
            if (sources.keys()!=partial["carried"].keys() or any(
                    digest(json.dumps(rows, **ENCODING).encode())!=partial["carried"][name]["sha256"]
                    for name,rows in sources.items())):
                raise ValueError("partial source changed before sealing")
        extra = {}
        official = folder / "manufacturer.json"
        if official.exists() and not official.is_symlink() and official.stat().st_size <= 6 << 20:
            evidence = json.loads(official.read_bytes())
            if evidence.get("producer") == state["commit"] and evidence.get("period") == cycle:
                extra["manufacturer"] = evidence
        atomic(path, {"schema": 1, "commit": commit, "period": cycle, "started": state["started"], **extra,
                      **({"kind": "gap", "baseline_sha256": state["baseline_sha256"]} if gap else {}),
                      "sources": sources, "failed": failed, "carried": state.get("carried", {})})
    data = path.read_bytes()
    sha = digest(data)
    batch = check_batch(data, sha, cycle, state["commit"])
    if partial is not None:
        save()
    origin = lineage(batch, sha)
    if state.setdefault("origin", origin) != origin:
        raise ValueError("frozen snapshot changed")
    # Already dispatched legacy jobs must finish on their original route.
    legacy = bool(state.get("runs") or state.get("consumer"))
    if not legacy:
        phase = hosted_delivery(folder, state, save)
        if phase == "quarantined":
            return finish(phase)
        if phase != "verify":
            return phase
    if reconcile:
        run = state["runs"][-1]
        result = build_status(state["consumer"], run, save)
        if mirror_only_failure(result):
            state["reconciled_primary_from"] = run["sn"]
        elif commit != state["commit"]:
            raise ValueError("failed batch requires original producer")
    for _ in range(90):
        phase = "verify" if not legacy or state.get("reconciled_primary_from") else processing(state, save)
        if phase == "verify":
            remaining = state.get("pending_sites", [])
            if remaining:
                stats = readback(origin, tuple(site for site in SITES if site not in remaining))
            else:
                stats = readback(origin)
            if state.get("published"):
                routes.cache_delivery(STATE / "baseline", state["published"], folder)
            if gap:
                state["coverage"] = stats
                return finish("accepted")
            previous = json.loads(cache.read_bytes()) if cache.exists() else {}
            atomic(cache, {**previous, **batch["sources"]})
            state["failures"] = 0
            return finish("accepted")
        if phase == "quarantined":
            return finish(phase)
        if phase == "retry":
            return phase
        time.sleep(20)
    return "pending"


def scheduled_tick(directory, now, commit):
    """Reserve the semi-monthly cursor. A gap day has a separate immutable snapshot."""
    ledger = directory / "state.json"
    before = json.loads(ledger.read_bytes()) if ledger.exists() else {}
    local = now.astimezone(BEIJING)
    today = local.strftime("%Y%m%d")
    clock = local.hour, local.minute
    if not GAP_START <= clock < (17, 0):
        return "outside Beijing daytime"
    early = clock < INCREMENT_START
    if early and gap_slot(today) is None:
        return "outside Beijing daytime"
    if early and (before.get("phase") != "accepted" or before.get("period") != period(now)):
        return "waiting for increment"
    for path in sorted((directory / "gaps").glob("*/state.json")):
        folder = path.parent
        date = folder.name
        if date >= today or gap_slot(date) is None:
            continue
        prior = json.loads(path.read_bytes())
        if prior.get("handoff") and not prior.get("phase") and (folder / ASSET).is_file():
            if early:
                return "waiting for prior handoff"
            return tick(folder, now, commit, gap=True)
    if not early:
        recover_mirrors(directory, before, now)
        result = tick(directory, now, commit)
        if result != "accepted" or gap_slot(today) is None:
            return result
        # Never start another job in the invocation that finished an increment.
        if before.get("phase") != "accepted" or before.get("period") != period(now):
            return result
    folder = directory / "gaps" / today
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return tick(folder, now, commit, gap=True)


def recover_mirrors(directory, primary, now):
    """Repair only the latest accepted site, never deploy a superseded snapshot."""
    records = [(primary, directory / "state.json", directory / primary.get("period", ""))]
    for path in (directory / "gaps").glob("*/state.json"):
        records.append((json.loads(path.read_bytes()), path, path.parent))
    accepted = [entry for entry in records if entry[0].get("phase") == "accepted"]
    if not accepted:
        return
    state, ledger, folder = max(accepted, key=lambda entry: entry[0]["period"])
    if state.get("delivery") != "degraded" or now.timestamp() - state.get("last_repair", 0) < 3600:
        return
    if state.get("pending_sites") == [SITES[0]] and "github" not in routes.routes():
        return
    state["last_repair"] = now.timestamp()
    def save():
        atomic(ledger, state)
        atomic(folder / "receipt.json", state)
    save()
    try:
        if routes.github().request("GET", "/releases/latest")["tag_name"] != state["published"]:
            return
        data = (folder / routes.INPUT).read_bytes()
        frozen = state["handoff"]
        if digest(data) != frozen["input"]:
            return
        job = json.loads(routes.members(data, {ASSET, routes.SITE, routes.MANIFEST, "job.json"})["job.json"])
        files = routes.advance(folder, frozen, save, job, frozen["input"], state["origin"])
        deliver(folder, state, save, files, job)
    except (*routes.ERRORS, RuntimeError) as error:
        print("mirror still pending", type(error).__name__)
    finally:
        if state.get("pending_sites"):
            state["delivery"] = "degraded"
            save()


def main():
    import fcntl

    if Path("/sys/class/dmi/id/sys_vendor").read_text().strip() != "Amazon EC2":
        raise RuntimeError("AWS host required")
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = scheduled_tick(STATE, datetime.now(timezone.utc), (ROOT / "REVISION").read_text().strip())
        print("laptop batch", result)
        return 1 if result == "quarantined" else 0


if __name__ == "__main__":
    sys.exit(main())
