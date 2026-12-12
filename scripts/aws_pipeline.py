"""Semi-monthly source-only producer. All publication decisions belong to CNB."""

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

from scripts.aws_batch import (ASSET, BEIJING, GAP_DAYS, HOSTS, REPO, SITES, atomic, check_batch, digest,
                               check_rows, lineage, period, tag)
from scripts.aws_collect import PROBE, ProxyError, check_live
from scripts.aws_mihomo import UNIT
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
    release = github_api().request("GET", "/releases/latest")
    if release.get("draft") or not release["tag_name"].startswith("cnb-data-"):
        raise ValueError("unverified planning baseline")
    expected = {asset["name"]: asset["digest"] for asset in release["assets"]}
    for host in SITES:
        try:
            result = requests.get(f"https://{host}/data/latest.json", timeout=20, allow_redirects=False)
            if result.status_code != 200 or expected["laptops-latest.json"] != "sha256:" + digest(result.content):
                continue
            items = result.json()["items"]
            if len(items) >= 50:
                atomic(target, items)
                sha = digest(result.content)
                atomic(binding, {"items": digest(target.read_bytes()), "payload": sha})
                return sha
        except requests.RequestException:
            continue
    raise ValueError("no matching published target snapshot")


def collect(directory, cache, *, gap=False):
    if not gap and cache.exists():
        try:
            freeze_peer_targets(directory)
        except (ValueError, OSError, subprocess.SubprocessError, KeyError):
            print("planning baseline unavailable, retaining accepted source hints")
    subprocess.run(["systemctl", "start", UNIT], timeout=750, check=True)
    try:
        for _ in range(30):
            try:
                check_live()
                break
            except (ProxyError, requests.RequestException):
                time.sleep(2)
        else:
            raise ProxyError("fresh Mihomo pool did not become healthy")
        isolated_worker(directory, cache, *([directory.name] if gap else []))
    finally:
        subprocess.run(["systemctl", "stop", UNIT], timeout=45, check=True)


def isolated_worker(directory, cache, *gap_day):
    # Check the same destination outside and inside the firewall. Collection gets
    # neither the dispatch credential nor the GitHub CLI profile.
    with socket.create_connection(PROBE, timeout=5):
        pass
    subprocess.run([
        "systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--unit=crawl-laptops-worker",
        "-p", "IPAddressDeny=any", "-p", "IPAddressAllow=localhost", "-p", "MemoryMax=768M",
        "-p", "RuntimeMaxSec=3300", "-p", "TasksMax=24", "-p", "UMask=0077",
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


def tick(directory, now, commit, *, gap=False):
    local = now.astimezone(BEIJING)
    if not (10, 30) <= (local.hour, local.minute) < (17, 0):
        return "outside Beijing daytime"
    ledger = directory / "state.json"
    state = json.loads(ledger.read_bytes()) if ledger.exists() else {}
    cycle = local.strftime("%Y%m%d") if gap else period(now)
    if gap and (cycle not in GAP_DAYS or directory.name != cycle):
        return "outside gap campaign"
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
                collect(folder, cache, gap=True)
            else:
                collect(folder, cache)
            state["completed_attempt"] = state["attempts"]
            save()
        if state.get("completed_attempt") != state["attempts"]:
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
        atomic(path, {"schema": 1, "commit": commit, "period": cycle, "started": state["started"],
                      **({"kind": "gap", "baseline_sha256": state["baseline_sha256"]} if gap else {}),
                      "sources": sources, "failed": failed, "carried": state.get("carried", {})})
    data = path.read_bytes()
    sha = digest(data)
    batch = check_batch(data, sha, cycle, state["commit"])
    origin = lineage(batch, sha)
    if state.setdefault("origin", origin) != origin:
        raise ValueError("frozen snapshot changed")
    if "draft" not in state:
        save()
        api = github_api()
        github = api.request("GET", "/commits/main")
        mirror = cnb("git/branches/main")["commit"]
        if github["sha"] != commit:
            raise ValueError("producer not at GitHub main")
        if mirror["commit"]["tree"]["sha"] != github["commit"]["tree"]["sha"]:
            raise ValueError("CNB and GitHub must have identical Git trees")
        state["consumer"] = mirror["sha"]
        state["draft"] = upload(api, path, origin)
        save()
    if reconcile:
        run = state["runs"][-1]
        result = build_status(state["consumer"], run, save)
        if mirror_only_failure(result):
            state["reconciled_primary_from"] = run["sn"]
        elif commit != state["commit"]:
            raise ValueError("failed batch requires original producer")
    for _ in range(90):
        phase = "verify" if state.get("reconciled_primary_from") else processing(state, save)
        if phase == "verify":
            stats = readback(origin)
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
    result = tick(directory, now, commit)
    day = now.astimezone(BEIJING).strftime("%Y%m%d")
    if result != "accepted" or day not in GAP_DAYS:
        return result
    # Never start another job in the same invocation that finished an increment.
    if before.get("phase") != "accepted" or before.get("period") != period(now):
        return result
    folder = directory / "gaps" / day
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return tick(folder, now, commit, gap=True)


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
