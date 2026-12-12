"""One CI processor for GitHub, CNB and GitLab. Only emit a private candidate."""

import io
import json
from datetime import datetime
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

import requests

from scripts.aws_batch import ASSET, MAX_BYTES, REPO, check_batch, digest, lineage
from scripts.download_verified_release import download_assets, valid_tag
from scripts.publish_github_release import GitHub

GITLAB = "https://gitlab.com/api/v4/projects/86120419"
PACKAGE = GITLAB + "/packages/generic/laptop-processing"
INPUT = "input.zip"
SITE = "verified-site.zip"
MANIFEST = "manifest.json"
PUBLIC = {"index.html", "app.js", "style.css", "data/manifest.json",
          "data/latest.json", "data/filter_conditions.json"}
LIMIT = 24 << 20


def members(data, names):
    if len(data) > LIMIT:
        raise ValueError("oversized archive")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if (set(z.namelist()) != names or len(z.namelist()) != len(names)
                or sum(i.file_size for i in z.infolist()) > LIMIT):
            raise ValueError("invalid processing archive inventory")
        return {name: z.read(name) for name in names}


def request_identity():
    ticket = os.environ["LAPTOP_TICKET"]
    sha = os.environ["LAPTOP_INPUT"]
    if not re.fullmatch("[a-f0-9]{32}", ticket) or not re.fullmatch("[a-f0-9]{64}", sha):
        raise ValueError("invalid handoff identity")
    return ticket, sha


def exchange(api, sha):
    ref = os.environ["LAPTOP_EXCHANGE"]
    if not re.fullmatch("[1-9][0-9]{0,18}", ref):
        raise ValueError("invalid private exchange")
    draft = api.request("GET", "/releases/" + ref)
    if draft.get("draft") is not True or draft.get("tag_name") != "work-" + sha:
        raise ValueError("unexpected exchange draft")
    return draft


def render(data, sha, ticket, platform, work):
    from scripts import process_aws_batch as processing
    from scripts.prepare_cnb_pages import prepare

    if digest(data) != sha:
        raise ValueError("input digest mismatch")
    payload = members(data, {ASSET, MANIFEST, SITE, "job.json"})
    job = json.loads(payload["job.json"])
    tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], text=True).strip()
    if (job["tree"] != tree or not valid_tag(job["baseline"])
            or not datetime.fromisoformat(job["frontend"]).tzinfo or type(job["rehearsal"]) is not bool):
        raise ValueError("processor tree or baseline mismatch")
    batch = check_batch(payload[ASSET], job["raw"], job["period"], job["producer"])
    origin = lineage(batch, job["raw"])
    for name in (SITE, MANIFEST):
        (work / name).write_bytes(payload[name])
    prior = json.loads(payload[MANIFEST])
    prepare(work / SITE, work / MANIFEST, work / "baseline")
    base = work / "baseline/data/latest.json"
    if (job["base_sha"] != prior["latestSha256"] or digest(base.read_bytes()) != prior["latestSha256"]
            or len(json.loads(base.read_bytes())["items"]) != prior["rowCount"] or prior["rowCount"] < 50):
        raise ValueError("invalid verified baseline")
    if not job["rehearsal"] and prior.get("aws", {}).get("period", "") >= batch["period"]:
        raise ValueError("stale batch")
    # Each invocation has its own checkout. No request may select an arbitrary script or path.
    processing.BASE = base
    if batch.get("kind") == "gap":
        processing.process_gap(batch, origin, work, job["frontend"], prior)
    else:
        processing.process(batch, origin, work, job["frontend"])
    latest = Path("docs/data/latest.json")
    processing.run("verify_publish_superset", "--baseline", base, "--candidate", latest)
    processing.run("audit_pages_payload", "--payload", latest, "--baseline", base)
    manifest = Path("docs/data/manifest.json")
    meta = json.loads(manifest.read_bytes())
    meta["processing"] = {"platform": platform, "ticket": ticket, "input": sha, "tree": tree,
                          "baseline": job["baseline"], "rehearsal": job["rehearsal"]}
    meta["assetHashes"] = {name: digest((Path("docs") / name).read_bytes())
                           for name in PUBLIC if name != "data/manifest.json"}
    if digest(latest.read_bytes()) != meta["latestSha256"]:
        raise ValueError("output hash mismatch")
    manifest.write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    # Never include job state, raw inputs or checkout-only files.
    result = work / f"result-{ticket}.zip"
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(PUBLIC):
            archive.write(Path("docs") / name, name)
    print("verified candidate", platform, ticket, meta["rowCount"], meta["latestSha256"])
    return result


def main():
    import sys
    platform = sys.argv[1]
    ticket, sha = request_identity()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        if platform == "gitlab":
            if (os.environ["CI_PROJECT_ID"] != "86120419" or os.environ["CI_COMMIT_BRANCH"] != "main"
                    or os.environ["CI_COMMIT_REF_PROTECTED"] != "true"):
                raise ValueError("expected protected laptop main")
            headers = {"JOB-TOKEN": os.environ["CI_JOB_TOKEN"]}
            url = f"{PACKAGE}/{sha}/{INPUT}"
            response = requests.get(url, headers=headers, timeout=90, allow_redirects=False)
            if response.is_redirect:
                # GitLab object storage uses signed URLs. Do not forward the job credential.
                location = response.headers["Location"]
                if not location.startswith("https://"):
                    raise ValueError("invalid storage redirect")
                response = requests.get(location, timeout=90, allow_redirects=False)
            if response.status_code != 200:
                raise ValueError("private input unavailable")
            result = render(response.content, sha, ticket, platform, work)
            response = requests.put(f"{PACKAGE}/{sha}/{result.name}", headers=headers,
                                    data=result.read_bytes(), timeout=90, allow_redirects=False)
            if response.status_code != 201:
                raise ValueError("candidate upload failed")
        elif platform in {"github", "cnb"}:
            token = os.getenv("GITHUB_PAT") or os.getenv("GH_TOKEN") or os.environ["GITHUB_TOKEN"]
            api = GitHub(REPO, token)
            draft = exchange(api, sha)
            if any(a["name"] == INPUT and a["size"] > LIMIT for a in draft["assets"]):
                raise ValueError("oversized input")
            download_assets(api, draft, [INPUT], work)
            result = render((work / INPUT).read_bytes(), sha, ticket, platform, work)
            api.upload(draft, result.name, result)
        else:
            raise ValueError("unknown processor")


if __name__ == "__main__":
    main()
