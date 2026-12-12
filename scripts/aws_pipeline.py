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

from scripts.aws_batch import (ASSET, BEIJING, HOSTS, REPO, SITES, atomic, check_batch, digest,
                               lineage, period, tag)
from scripts.aws_collect import PROBE, ProxyError, check_live
from scripts.aws_mihomo import UNIT
from scripts.publish_github_release import GitHub

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("/var/lib/crawl-laptops")
MIRROR = "xuerui911-mirror/crawl_laptops"
RETRIES = 2


def collect(directory, cache):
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
        isolated_worker(directory, cache)
    finally:
        subprocess.run(["systemctl", "stop", UNIT], timeout=45, check=True)


def isolated_worker(directory, cache):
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
        sys.executable, "-B", "-m", "scripts.aws_collect", str(directory), str(cache),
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


def readback(origin, sites=SITES[:2]):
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


def quota_available():
    token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "quota").read_text().strip()
    response = requests.get("https://codeberg.org/api/v1/user/quota/check",
                            params={"subject": "size:repos:all"}, headers={"Authorization": "token " + token},
                            allow_redirects=False, timeout=20)
    response.raise_for_status()
    return response.json() is True


def mirror_tick(state, now, save):
    """An unavailable secondary host must not replay the merge or stall the next cycle."""
    mirror = state.setdefault("codeberg", {"status": "pending"})
    if mirror["status"] == "verified":
        return
    if mirror.get("run") and not mirror["run"].get("failed"):
        result = build_status(mirror["commit"], mirror["run"], save)
        if result["status"] == "success":
            readback(state["origin"], SITES[2:])
            mirror["status"] = "verified"
        elif result["status"] in ("error", "failed", "cancel", "canceled"):
            mirror["run"]["failed"] = True
            mirror["status"] = "failed"
        save()
        return
    day = now.astimezone(BEIJING).date().isoformat()
    if mirror.get("checked") == day:
        return
    mirror["checked"] = day
    if not quota_available():
        mirror["status"] = "quota_blocked"
        save()
        return
    mirror["commit"] = cnb("git/branches/main")["commit"]["sha"]
    release = release_tag(state["origin"])
    mirror["run"] = {"title": f"codeberg {release} {day}"}
    mirror["status"] = "pending"
    save()
    response = cnb("build/start", body={
        "branch": "main", "sha": mirror["commit"], "event": "api_trigger", "sync": "false",
        "title": mirror["run"]["title"], "env": {"AWS_CODEBERG_TAG": release}})
    if response.get("success") is True and response.get("sn"):
        mirror["run"]["sn"] = response["sn"]
        save()


def tick(directory, now, commit):
    local = now.astimezone(BEIJING)
    if not (10, 30) <= (local.hour, local.minute) < (17, 0):
        return "outside Beijing daytime"
    ledger = directory / "state.json"
    state = json.loads(ledger.read_bytes()) if ledger.exists() else {}
    cycle = period(now)
    if state.get("phase") in {"accepted", "quarantined"}:
        if state.get("failures", 0) >= 2:
            raise RuntimeError("two failed batches, circuit open")
        if cycle <= state["period"]:
            if state["phase"] == "accepted":
                def save_mirror():
                    atomic(ledger, state)
                    atomic(directory / state["period"] / "receipt.json", state)
                mirror_tick(state, now, save_mirror)
            return state["phase"]
        state = {"failures": state.get("failures", 0)}
    state.setdefault("started", now.isoformat())
    state.setdefault("period", cycle)
    state.setdefault("commit", commit)
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("invalid installed revision")
    cycle = state["period"]
    folder = directory / cycle
    folder.mkdir(mode=0o700, exist_ok=True)
    path, cache = folder / ASSET, directory / "accepted.json"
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
        if shutil.disk_usage(directory).free < 256 * 1024 * 1024:
            raise RuntimeError("low free space")
        if state.get("attempts", 0) < 2:
            state["attempts"] = state.get("attempts", 0) + 1
            save()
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
        atomic(path, {"schema": 1, "commit": commit, "period": cycle, "started": state["started"],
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
            readback(origin)
            previous = json.loads(cache.read_bytes()) if cache.exists() else {}
            atomic(cache, {**previous, **batch["sources"]})
            state["failures"] = 0
            state["codeberg"] = {"status": "pending"}
            finish("accepted")
            mirror_tick(state, now, lambda: finish("accepted"))
            return "accepted"
        if phase == "quarantined":
            return finish(phase)
        if phase == "retry":
            return phase
        time.sleep(20)
    return "pending"


def main():
    import fcntl

    if Path("/sys/class/dmi/id/sys_vendor").read_text().strip() != "Amazon EC2":
        raise RuntimeError("AWS host required")
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = tick(STATE, datetime.now(timezone.utc), (ROOT / "REVISION").read_text().strip())
        print("laptop batch", result)
        if result == "accepted":
            print("Codeberg", json.loads((STATE / "state.json").read_bytes())["codeberg"]["status"])
        return 1 if result == "quarantined" else 0


if __name__ == "__main__":
    sys.exit(main())
