"""Bind an independent, bounded AWS manufacturer inspection to a verified Release.

The AWS operator keeps the supplier material private. The hosted processor
receives only a draft identifier and digest, and verifies them before parsing.
"""
import json
import os
from pathlib import Path
import re

import requests

from scripts.aws_batch import atomic, digest
from scripts.download_verified_release import download_assets, select_release, uploaded_assets
from scripts.oem_documents import BUNDLE_LIMIT, unpack

FILE = "manufacturer.json"


def _name(sha):
    return "laptop-oem-" + sha


def upload(api, path):
    sha = digest(path.read_bytes())
    name = _name(sha)
    producer = json.loads(path.read_bytes())["producer"]
    matches = [r for r in api.request("GET", "/releases?per_page=100") if r["tag_name"]==name]
    if len(matches)>1:
        raise ValueError("ambiguous inspection draft")
    draft = matches[0] if matches else api.request("POST","/releases",{
        "name":name, "tag_name":name, "target_commitish":producer, "draft":True, "make_latest":"false"})
    if not draft.get("draft") or draft["target_commitish"]!=producer:
        raise ValueError("inspection must remain a private draft")
    if not draft["assets"]:
        api.upload(draft,FILE,path)
    entries = api.assets(draft)
    if (len(entries)!=1 or entries[0]["name"]!=FILE or entries[0]["state"]!="uploaded"
            or entries[0]["digest"]!="sha256:"+sha or entries[0]["size"]!=path.stat().st_size):
        raise ValueError("unverified manufacturer upload")
    return {"AWS_OEM_ID":str(draft["id"]), "AWS_OEM_SHA256":sha}


def _published_reference(api, published, planned):
    # The hosted caller already verified the current release manifest. The
    # published digest commits to every byte, including the original producer.
    if not published or digest(published) != planned:
        raise ValueError("unverified release for manufacturer replay")
    pipeline = json.loads(published)["pipeline"]
    audit = pipeline["manufacturer"]
    tag = audit.get("source_release") or pipeline["reprocessed_from"]
    release = select_release(api, tag, allow_legacy=False)
    asset = uploaded_assets(release).get("laptops-latest.json", {})
    identity = asset.get("digest") or ""
    if (not re.fullmatch("sha256:[a-f0-9]{64}", identity)
            or not re.fullmatch("[a-f0-9]{64}", audit.get("digest") or "")):
        raise ValueError("unverified source for manufacturer replay")
    return audit, tag, identity[7:]


def receive(api, directory, baseline, planned, *, published=None):
    number, sha = os.getenv("AWS_OEM_ID"), os.getenv("AWS_OEM_SHA256")
    replay = os.getenv("AWS_OEM_REPLAY_ID")
    if replay is not None:
        if number is not None or sha is not None:
            raise ValueError("cannot mix new and published manufacturer inputs")
        audit, baseline, planned = _published_reference(api, published, planned)
        number, sha = replay, audit["digest"]
    elif number is None and sha is None:
        return None
    if not re.fullmatch("[1-9][0-9]{0,18}",number or "") or not re.fullmatch("[a-f0-9]{64}",sha or ""):
        raise ValueError("missing manufacturer reference")
    draft=api.request("GET","/releases/"+number)
    producer = draft["target_commitish"] if replay is not None else api.request("GET","/commits/main")["sha"]
    if (draft["id"]!=int(number) or draft.get("draft") is not True
            or draft["tag_name"]!=_name(sha) or draft["target_commitish"]!=producer
            or len(draft["assets"])!=1 or draft["assets"][0]["name"]!=FILE
            or draft["assets"][0]["state"]!="uploaded" or draft["assets"][0]["digest"]!="sha256:"+sha
            or not 0 < draft["assets"][0]["size"] <= BUNDLE_LIMIT):
        raise ValueError("untrusted manufacturer draft")
    download_assets(api,draft,[FILE],directory)
    raw=(directory/FILE).read_bytes()
    if len(raw)!=draft["assets"][0]["size"] or digest(raw)!=sha:
        raise ValueError("manufacturer digest mismatch")
    bundle=json.loads(raw)
    if (bundle.get("baseline")!=baseline or bundle.get("baseline_sha256")!=planned
            or bundle["producer"]!=producer or not bundle["pages"]):
        raise ValueError("inspection baseline changed")
    if replay is not None:
        if (bundle["period"] != audit["period"] or len(bundle["pages"]) != audit["pages"]
                or not re.fullmatch("[0-9a-f]{40}", producer)):
            raise ValueError("changed manufacturer replay")
        # Reapply age, host, day, duplicate and content checks to the original documents.
        for _ in unpack(bundle, audit["period"], producer):
            pass
    return bundle


def main():
    import fcntl
    import subprocess
    import time
    from datetime import datetime
    from scripts.aws_batch import BEIJING
    from scripts.aws_pipeline import (STATE, ROOT, UNIT, check_live, isolated_worker, freeze_peer_targets,
                                      start_pool, routes, ProxyError)

    if Path("/sys/class/dmi/id/sys_vendor").read_text().strip()!="Amazon EC2":
        raise ValueError("AWS only")
    with (STATE/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        now=datetime.now(BEIJING)
        if not (8,25) <= (now.hour,now.minute) <= (15,30):
            raise ValueError("outside collection window")
        api=routes.github()
        rev=(ROOT/"REVISION").read_text().strip()
        if api.request("GET","/commits/main")["sha"]!=rev:
            raise ValueError("installed producer is stale")
        baseline, assets=routes.load_baseline(STATE/"baseline")
        planned=json.loads(assets[routes.MANIFEST])["latestSha256"]
        day=now.strftime("%Y%m%d")
        folder=STATE/"manufacturer"/(day+"-"+rev[:12]+"-"+planned[:12])
        folder.mkdir(parents=True,mode=0o700,exist_ok=True)
        if (folder.is_symlink() or (folder/FILE).is_symlink()
                or (folder/"target-digest.json").is_symlink() or (folder/"peer-targets.json").is_symlink()):
            raise ValueError("unsafe inspection directory")
        if freeze_peer_targets(folder)!=planned:
            raise ValueError("unbound manufacturer plan")
        path=folder/FILE
        marker=folder/"inspection-started.json"
        context={"producer":rev,"baseline_sha256":planned,"baseline":baseline,"period":day}
        if path.exists() and (not marker.is_file() or json.loads(marker.read_bytes())!=context):
            raise ValueError("unbound previous capture")
        if not path.exists():
            # A failed scheduled preflight may have exhausted the previous
            # group. Try at most one alternative, never retry a started worker.
            scheduled=STATE/"gaps"/day
            ledger=scheduled/"state.json"
            prior=json.loads(ledger.read_bytes()) if ledger.exists() else {}
            shift=int(bool(prior.get("failed_preflight_at")))
            if (folder/"inspection-started.json").exists():
                raise ValueError("inspection already started without a sealed result")
            for offset in range(shift, shift+2):
                ready=False
                try:
                    start_pool(scheduled, STATE/"accepted.json", True, offset=offset)
                    for _ in range(30):
                        try:
                            healthy=check_live()
                            print("manufacturer healthy routes",healthy,flush=True)
                            ready=True
                            break
                        except (ProxyError, requests.RequestException):
                            time.sleep(2)
                    if ready:
                        atomic(marker,context)
                        mode = "--supplement" if os.getenv("LAPTOP_INCLUDE_PC") == "1" else "--manufacturer"
                        isolated_worker(folder, STATE/"accepted.json", mode)
                        break
                finally:
                    subprocess.run(["systemctl","stop", UNIT],check=True,timeout=45)
            if not ready:
                raise ProxyError("no verified subscription pool")
        if (not path.is_file() or path.is_symlink() or path.stat().st_size>BUNDLE_LIMIT
                or not marker.is_file() or marker.is_symlink() or json.loads(marker.read_bytes())!=context
                or freeze_peer_targets(folder)!=planned):
            raise ValueError("incomplete or changed inspection")
        data=json.loads(path.read_bytes())
        if not data.get("pages") or data.get("period")!=day or data.get("producer")!=rev:
            raise ValueError("no fresh manufacturer pages")
        if data.get("baseline",baseline)!=baseline or data.get("baseline_sha256",planned)!=planned:
            raise ValueError("changed baseline")
        data.update(baseline=baseline,baseline_sha256=planned)
        for _ in unpack(data, day, rev):
            pass
        if (api.request("GET","/releases/latest")["tag_name"]!=baseline
                or api.request("GET","/commits/main")["sha"]!=rev):
            raise ValueError("superseded inspection")
        atomic(path,data)
        receipt=upload(api,path)
        atomic(folder/"exchange.json",receipt)
        print("verified manufacturer capture",len(data["pages"]),receipt["AWS_OEM_SHA256"],flush=True)


if __name__=="__main__":
    main()
