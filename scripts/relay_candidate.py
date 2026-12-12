"""Single-writer transport of a selected, prebuilt CI result. No product processing."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError

import requests

from scripts.aws_batch import SITES, digest, tag
from scripts.download_verified_release import complete_release
from scripts.hosted_processor import MANIFEST, PUBLIC, SITE
from scripts.processor_routes import PRIVATE, github, routes, save_bytes


def matched(site, files):
    for name in ("data/manifest.json", "data/latest.json", "index.html", "app.js", "style.css",
                 "data/filter_conditions.json"):
        url = "https://" + site + "/" + ("" if name == "index.html" else name)
        try:
            response = requests.get(url, params={"check": time.time_ns()}, timeout=20,
                                    allow_redirects=False, headers={"Cache-Control": "no-cache"})
        except requests.RequestException:
            return False
        if response.status_code != 200 or response.content != files[name]:
            return False
    return True


def cloudflare(files, commit):
    # Wrangler uploads the already audited files. No checkout, build command,
    # Git credential, platform token or archive-supplied executable is used.
    cf = json.loads((PRIVATE / "cloudflare").read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        for name in PUBLIC:
            path = Path(tmp) / "public" / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(files[name])
        result = subprocess.run([
            "/opt/crawl-laptops-bin/node_modules/.bin/wrangler", "pages", "deploy", "public",
            "--project-name", "crawl-laptops", "--branch", "main", "--commit-hash", commit,
        ], cwd=tmp, env={"CI": "true", "HOME": tmp, "PATH": "/opt/crawl-laptops-bin:/usr/bin:/bin",
                         "CLOUDFLARE_API_TOKEN": cf["token"], "CLOUDFLARE_ACCOUNT_ID": cf["account"],
                         "WRANGLER_SEND_METRICS": "false"}, timeout=240, capture_output=True)
        if result.returncode:
            raise RuntimeError("Cloudflare rejected the prebuilt site")


def release_once(api, folder, state, save, files, job):
    origin = state["origin"]
    name = "cnb-data-" + tag(origin["period"], origin["sha256"])
    latest = api.request("GET", "/releases/latest")
    if not complete_release(latest) or latest["tag_name"] not in (job["baseline"], name):
        raise ValueError("another release superseded this job")
    save_bytes(folder / MANIFEST, files["data/manifest.json"])
    save_bytes(folder / "laptops-latest.json", files["data/latest.json"])
    assets = {key: folder / key for key in (MANIFEST, SITE, "laptops-latest.json")}
    if latest["tag_name"] == name:
        release = latest
    else:
        if not state.get("output_id"):
            matches = [r for r in api.request("GET", "/releases?per_page=100") if r["tag_name"] == name]
            if len(matches) > 1:
                raise ValueError("ambiguous output release")
            release = matches[0] if matches else api.request("POST", "/releases", {
                "name": name, "tag_name": name, "target_commitish": origin["producer"],
                "draft": True, "make_latest": "false"})
            state["output_id"] = release["id"]
            save()
        release = api.request("GET", "/releases/" + str(state["output_id"]))
        if (not release["draft"] or release["tag_name"] != name
                or release["target_commitish"] != origin["producer"]):
            raise ValueError("output identity mismatch")
    uploaded = {a["name"]: a for a in api.assets(release)}
    if uploaded.keys() - assets.keys():
        raise ValueError("unexpected public assets")
    for key, path in assets.items():
        if key not in uploaded and release["draft"]:
            api.upload(release, key, path)
    hashes = {a["name"]: a["digest"] for a in api.assets(release) if a["state"] == "uploaded"}
    if hashes != {k: "sha256:" + digest(v.read_bytes()) for k, v in assets.items()}:
        raise ValueError("release bytes differ from selected result")
    if release["draft"]:
        if api.request("GET", "/releases/latest")["tag_name"] != job["baseline"]:
            raise ValueError("baseline changed before publication")
        api.request("PATCH", f'/releases/{release["id"]}', {"draft": False, "make_latest": "true"})
    state["published"] = name
    save()
    return name


def deliver(folder, state, save, files, job):
    """Only the winner may reach the public endpoints, including during recovery."""
    frozen = state["handoff"]
    if (job["rehearsal"] or json.loads(files["data/manifest.json"])["processing"]["rehearsal"] is not False
            or frozen["winner"]["ticket"] != json.loads(files["data/manifest.json"])["processing"]["ticket"]
            or digest((folder / SITE).read_bytes()) != frozen["output"]):
        raise ValueError("non-production or unbound output")
    try:
        api = github()
        name = release_once(api, folder, state, save, files, job)
    except (OSError, subprocess.SubprocessError) as error:
        # A GitHub outage cannot force publication on top of a newer CF baseline.
        # Only serve the staged bytes when the live baseline hash is still exact.
        if isinstance(error, HTTPError) and error.code < 500 and error.code not in (403, 429):
            raise
        if not matched(SITES[1], files):
            current = requests.get("https://" + SITES[1] + "/data/latest.json", timeout=20)
            if current.status_code != 200 or digest(current.content) != job["base_sha"]:
                raise ValueError("cannot verify offline Cloudflare baseline")
            cloudflare(files, state["commit"])
        state["delivery"] = "release_pending"
        save()
        return False

    if not matched(SITES[1], files):
        if time.time() - state.get("cloudflare_sent", 0) >= 600:
            try:
                cloudflare(files, state["commit"])
            except (OSError, RuntimeError, subprocess.SubprocessError):
                print("Cloudflare transport unavailable; continue the other sites")
            state["cloudflare_sent"] = time.time()
            save()
    if "github" in routes() and time.time() - state.get("pages_sent", 0) >= 1800 and not matched(SITES[0], files):
        state["pages_sent"] = time.time()
        save()
        try:
            api.request("POST", "/actions/workflows/cnb-pages.yml/dispatches",
                        {"ref": "main", "inputs": {"release_tag": name}})
        except OSError:
            print("GitHub Pages unavailable; verified Release and Cloudflare retained")
    for attempt in range(12):
        with ThreadPoolExecutor(max_workers=3) as pool:
            states = list(pool.map(lambda host: matched(host, files), SITES))
        pending = [host for host, success in zip(SITES, states) if not success]
        state["pending_sites"] = pending
        state["delivery"] = "pending" if pending else "verified"
        save()
        if not pending:
            return True
        if len(pending) == 1 and (attempt == 11 or ("github" not in routes() and pending == [SITES[0]])):
            state["delivery"] = "degraded"
            save()
            return True
        if attempt < 11:
            time.sleep(15)
    return False
