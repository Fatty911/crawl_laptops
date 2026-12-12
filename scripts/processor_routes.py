"""AWS control plane: freeze inputs, dispatch isolated CI workers, accept one result."""

import io
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time
import urllib.parse
from urllib.error import HTTPError
import zipfile

import requests

from scripts.aws_batch import ASSET, REPO, atomic, check_batch, digest
from scripts.download_verified_release import complete_release, download_assets
from scripts.hosted_processor import GITLAB, INPUT, MANIFEST, PUBLIC, SITE, members
from scripts.publish_github_release import GitHub

CNB = "https://api.cnb.cool/xuerui911-mirror/crawl_laptops/-/"
FLOW = "process-aws.yml"
ROOT = Path(__file__).resolve().parents[1]
PRIVATE = Path("/etc/crawl-laptops")
DEFAULT = ("github", "cnb", "gitlab")
WAIT = 12 * 60
ERRORS = (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.SubprocessError)


class Refused(ValueError):
    """A provider explicitly declined the request; no dispatch to reconcile."""


def routes():
    names = tuple(s.strip() for s in os.getenv("LAPTOP_PROCESSORS", ",".join(DEFAULT)).split(","))
    if len(set(names)) != len(names) or not set(names) <= set(DEFAULT):
        raise ValueError("invalid processor list")
    return names


def github():
    token = subprocess.check_output(["gh", "auth", "token", "--hostname", "github.com"],
                                    text=True, timeout=15).strip()
    return GitHub(REPO, token)


def request(host, path, *, body=None, method=None, binary=False):
    if host == "gitlab":
        url = GITLAB + path
        headers = {"PRIVATE-TOKEN": (PRIVATE / "gitlab").read_text().strip()}
    else:
        url = CNB + path
        headers = {"Authorization": "Bearer " + os.environ["CNB_BUILD_TOKEN"], "Accept": "application/json"}
    response = requests.request(method or ("POST" if body else "GET"), url, headers=headers,
                                json=None if binary else body, data=body if binary else None,
                                timeout=60, allow_redirects=False)
    if binary and method is None and response.is_redirect:
        location = response.headers["Location"]
        if not location.startswith("https://"):
            raise ValueError("invalid storage location")
        response = requests.get(location, timeout=60, allow_redirects=False)
    if response.status_code in (401, 402, 403, 422, 429):
        raise Refused(f"{host} HTTP {response.status_code}")
    if not 200 <= response.status_code < 300:
        raise ValueError(f"{host} HTTP {response.status_code}")
    return response.content if binary else response.json()


def gitlab_project():
    project = request("gitlab", "")
    if (project["visibility"] != "private" or project["path_with_namespace"] != "xuerui911/crawl_laptops"
            or project["default_branch"] != "main" or not project["jobs_enabled"]):
        raise ValueError("private GitLab pipeline required")
    branch = request("gitlab", "/repository/branches/main")
    if branch["protected"] is not True:
        raise ValueError("unprotected GitLab ref")
    return branch["commit"]["id"]


def save_bytes(path, data):
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def archive(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def load_baseline(cache, *, offline=False):
    """Keep a local copy of the last complete, digest-verified public Release."""
    pointer = cache / "baseline.json"
    cached = json.loads(pointer.read_bytes()) if pointer.exists() else None
    if not offline:
        try:
            api = github()
            current = api.request("GET", "/releases/latest")
        except ERRORS:
            if not cached:
                raise
            print("release API unavailable, using cached verified baseline")
        else:
            if not complete_release(current):
                raise ValueError("incomplete latest release")
            hashes = {a["name"]: a["digest"] for a in current["assets"]}
            cached = {"tag": current["tag_name"], "site": hashes[SITE], "manifest": hashes[MANIFEST]}
            for key in ("site", "manifest"):
                if not re.fullmatch("sha256:[0-9a-f]{64}", cached[key]):
                    raise ValueError("missing baseline digest")
            if (not pointer.exists() or json.loads(pointer.read_bytes()) != cached
                    or not all((cache / cached[k][7:]).exists() for k in ("site", "manifest"))):
                cache.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=cache) as tmp:
                    download_assets(api, current, [SITE, MANIFEST], Path(tmp))
                    for name, key in ((SITE, "site"), (MANIFEST, "manifest")):
                        (Path(tmp) / name).replace(cache / cached[key][7:])
                atomic(pointer, cached)
    if not cached:
        raise ValueError("no verified baseline")
    files = {}
    for name, key in ((SITE, "site"), (MANIFEST, "manifest")):
        files[name] = (cache / cached[key][7:]).read_bytes()
        if "sha256:" + digest(files[name]) != cached[key]:
            raise ValueError("cached baseline mismatch")
    return cached["tag"], files


def cache_delivery(cache, name, folder):
    """Make the freshly verified Release usable on the next offline cycle."""
    cache.mkdir(parents=True, exist_ok=True)
    pointer = {"tag": name}
    for key, asset in (("site", SITE), ("manifest", MANIFEST)):
        data = (folder / asset).read_bytes()
        pointer[key] = "sha256:" + digest(data)
        save_bytes(cache / digest(data), data)
    atomic(cache / "baseline.json", pointer)


def freeze(folder, cache, producer, tree, frontend, *, rehearsal=False):
    target = folder / INPUT
    if not target.exists():
        baseline, files = load_baseline(cache)
        raw = (folder / ASSET).read_bytes()
        period = json.loads(raw)["period"]
        batch = check_batch(raw, digest(raw), period, producer)
        job = {"period": period, "producer": producer, "tree": tree, "raw": digest(raw),
               "frontend": frontend, "baseline": baseline, "rehearsal": rehearsal,
               "base_sha": json.loads(files[MANIFEST])["latestSha256"]}
        if batch.get("kind") == "gap" and batch["baseline_sha256"] != json.loads(files[MANIFEST])["latestSha256"]:
            raise ValueError("gap was planned from another baseline")
        files[ASSET] = raw
        files["job.json"] = json.dumps(job, sort_keys=True).encode()
        save_bytes(target, archive(files))
    data = target.read_bytes()
    files = members(data, {SITE, MANIFEST, ASSET, "job.json"})
    job = json.loads(files["job.json"])
    if (job["producer"] != producer or job["tree"] != tree or job["rehearsal"] != rehearsal
            or files[ASSET] != (folder / ASSET).read_bytes() or digest(files[ASSET]) != job["raw"]):
        raise ValueError("frozen job mismatch")
    return job, digest(data)


def exchange(api, folder, sha, producer):
    name = "work-" + sha
    matches = [r for r in api.request("GET", "/releases?per_page=100") if r["tag_name"] == name]
    if len(matches) > 1:
        raise ValueError("ambiguous exchange")
    draft = matches[0] if matches else api.request("POST", "/releases", {
        "name": name, "tag_name": name, "target_commitish": producer, "draft": True, "make_latest": "false"})
    if not draft["draft"] or draft["target_commitish"] != producer:
        raise ValueError("unexpected exchange")
    if not any(a["name"] == INPUT for a in draft["assets"]):
        api.upload(draft, INPUT, folder / INPUT)
    if [a["digest"] for a in api.assets(draft) if a["name"] == INPUT] != ["sha256:" + sha]:
        raise ValueError("private exchange digest mismatch")
    return draft["id"]


def gitlab_file(sha, name):
    return f"/packages/generic/laptop-processing/{sha}/{name}"


def prepare_route(name, folder, job, sha):
    ticket = secrets.token_hex(16)
    record = {"name": name, "ticket": ticket, "created": time.time()}
    if name == "gitlab":
        record["commit"] = gitlab_project()
        path = gitlab_file(sha, INPUT)
        try:
            existing = request(name, path, binary=True)
        except ValueError as exc:
            if str(exc) != "gitlab HTTP 404":
                raise
            request(name, path, body=(folder / INPUT).read_bytes(), method="PUT", binary=True)
            existing = request(name, path, binary=True)
        if digest(existing) != sha:
            raise ValueError("GitLab input mismatch")
    else:
        api = github()
        if name == "github":
            if api.request("GET", "")["visibility"] != "public":
                raise ValueError("private Actions requires a new budget decision")
            if api.request("GET", "/actions/workflows/" + FLOW)["state"] != "active":
                raise ValueError("workflow inactive")
            head = api.request("GET", "/commits/main")
        else:
            head = request(name, "git/branches/main")["commit"]
        if head["commit"]["tree"]["sha"] != job["tree"]:
            raise ValueError("workflow source tree differs")
        record.update(commit=head["sha"], exchange=exchange(api, folder, sha, job["producer"]))
    return record


def dispatch(record, sha):
    name, ticket = record["name"], record["ticket"]
    env = {"LAPTOP_INPUT": sha, "LAPTOP_TICKET": ticket}
    if name == "github":
        result = github().request("POST", "/actions/workflows/" + FLOW + "/dispatches",
                                  {"ref": "main", "inputs": {"ticket": ticket, "input_sha": sha,
                                                             "exchange": str(record["exchange"])}})
        return (result or {}).get("workflow_run_id")
    if name == "gitlab":
        variables = [{"key": k, "value": v} for k, v in env.items()]
        return request(name, "/pipeline", body={"ref": "main", "variables": variables})["id"]
    env["LAPTOP_EXCHANGE"] = str(record["exchange"])
    response = request(name, "build/start", body={
        "branch": "main", "sha": record["commit"], "event": "api_trigger", "sync": "false",
        "title": "laptop-" + ticket, "env": env})
    return response.get("sn") if response.get("success") else None


def status(record):
    name, ref, ticket = record["name"], record["commit"], record["ticket"]
    run = record.get("id")
    title = "laptop-" + ticket
    if name == "github":
        api = github()
        if not run:
            rows = api.request("GET", "/actions/workflows/" + FLOW + "/runs?event=workflow_dispatch&per_page=60")
            ids = [x["id"] for x in rows["workflow_runs"] if x["display_title"] == title and x["head_sha"] == ref]
            if len(ids) != 1:
                return "pending"
            run = ids[0]
        item = api.request("GET", "/actions/runs/" + str(int(run)))
        if (item["head_sha"] != ref or item["event"] != "workflow_dispatch" or item["head_branch"] != "main"
                or item["display_title"] != title or item["path"].split("@")[0] != ".github/workflows/" + FLOW):
            return "failed"
        record["id"] = run
        return ("success" if item["conclusion"] == "success" else "failed") if item["status"] == "completed" else "pending"
    if name == "gitlab":
        if not run:
            ids = [i["id"] for i in request(name, "/pipelines?ref=main&source=api&name=" + title)
                   if i["name"] == title and i["sha"] == ref]
            if len(ids) != 1:
                return "pending"
            run = ids[0]
        item = request(name, "/pipelines/" + str(int(run)))
        if item["sha"] != ref or item["ref"] != "main" or item["source"] != "api" or item["name"] != title:
            return "failed"
        record["id"] = run
        result = item["status"]
    else:
        rows = request(name, "build/logs?" + urllib.parse.urlencode(
            {"event": "api_trigger", "title": title, "sha": ref, "page_size": 30}))["data"]
        ids = [i["sn"] for i in rows if i["sha"] == ref and i["event"] == "api_trigger"
               and i["slug"] == "xuerui911-mirror/crawl_laptops" and i["title"] == title
               and i["sourceRef"] in ("main", "refs/heads/main")]
        if len(ids) != 1 or (run and ids[0] != run) or not re.fullmatch("[A-Za-z0-9_-]+", ids[0]):
            return "pending"
        record["id"] = ids[0]
        result = request(name, "build/status/" + ids[0])["status"]
    if result in ("failed", "error", "skipped", "cancel", "canceled", "manual"):
        return "failed"
    return "success" if result == "success" else "pending"


def candidate(record, sha):
    name = "result-" + record["ticket"] + ".zip"
    if record["name"] == "gitlab":
        return request("gitlab", gitlab_file(sha, name), binary=True)
    api = github()
    draft = api.request("GET", "/releases/" + str(record["exchange"]))
    if draft["draft"] is not True or draft["tag_name"] != "work-" + sha:
        raise ValueError("wrong result store")
    with tempfile.TemporaryDirectory() as tmp:
        download_assets(api, draft, [name], Path(tmp))
        return (Path(tmp) / name).read_bytes()


def verify(data, record, job, sha, origin):
    files = members(data, PUBLIC)
    manifest = json.loads(files["data/manifest.json"])
    expected = {"platform": record["name"], "ticket": record["ticket"], "input": sha, "tree": job["tree"],
                "baseline": job["baseline"], "rehearsal": job["rehearsal"]}
    payload = json.loads(files["data/latest.json"])
    assets = {name: digest(files[name]) for name in PUBLIC if name != "data/manifest.json"}
    if (manifest.get("assetHashes") != assets or manifest.get("processing") != expected
            or manifest.get("aws") != origin or payload.get("aws") != origin
            or manifest["latestSha256"] != digest(files["data/latest.json"]) or manifest["rowCount"] < 50
            or manifest["rowCount"] != len(payload["items"]) or manifest["rowCount"] != payload["count"]):
        raise ValueError("untrusted processor output")
    return files


def advance(folder, ledger, save, job, sha, origin, order=None):
    """One attempt per enabled provider. Never give a worker release ownership."""
    order = routes() if order is None else order
    if ledger.setdefault("input", sha) != sha:
        raise ValueError("cannot change an in-flight handoff")
    target = folder / SITE
    if ledger.get("winner"):
        data = target.read_bytes()
        if digest(data) != ledger["output"]:
            raise ValueError("selected output changed")
        return verify(data, ledger["winner"], job, sha, origin)
    runs = ledger.setdefault("attempts", [])
    for record in runs:
        if record["name"] not in order or record.get("failed"):
            continue
        try:
            result = status(record)
            record["status"] = result
            save()
            if result == "success":
                data = candidate(record, sha)
                files = verify(data, record, job, sha, origin)
                save_bytes(target, data)
                ledger.update(winner=record.copy(), output=digest(data))
                save()
                return files
            if result == "failed":
                record["failed"] = True
            else:
                record.pop("unavailable", None)
        except ERRORS as error:
            record["error"] = type(error).__name__
            record["unavailable"] = record.get("unavailable", 0) + 1
        save()
        if (not record.get("failed") and record.get("unavailable", 0) < 3
                and time.time() - record["created"] < WAIT):
            return None
    for name in order:
        if any(r["name"] == name for r in runs):
            continue
        try:
            record = prepare_route(name, folder, job, sha)
        except ERRORS as error:
            ledger.setdefault("unavailable", {})[name] = type(error).__name__
            print("processor unavailable", name, type(error).__name__, flush=True)
            save()
            continue
        runs.append(record)
        save()
        try:
            record["id"] = dispatch(record, sha)
        except ERRORS as error:
            record["error"] = type(error).__name__
            if isinstance(error, Refused) or (isinstance(error, HTTPError) and error.code in (401, 402, 403, 422, 429)):
                record.update(failed=True, status="refused")
                save()
                continue
        save()
        print("processor dispatched", name, record.get("id"), flush=True)
        return None
    if runs and all(r.get("failed") for r in runs) and set(order) <= {r["name"] for r in runs}:
        raise Exhausted("all processors returned terminal failures")
    raise RuntimeError("no verified result yet; frozen inputs and dispatch IDs retained")


class Exhausted(RuntimeError):
    pass
