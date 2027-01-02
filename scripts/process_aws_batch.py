"""Process one immutable AWS snapshot in CNB. No crawler network access here."""

import json
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

from scripts.aws_batch import ASSET, HOSTS, MAX_BYTES, REPO, check_batch, check_rows, digest, lineage, tag
from scripts.download_verified_release import download_assets, select_release
from scripts.catalog_evidence import apply_listing_facts
from scripts.gap_evidence import attach_links
from scripts.hosted_processor import PUBLIC
from scripts.hardware_blocklist import active_block_reasons
from scripts.merge_data import revalidate_payload
from scripts.zol_provenance import HISTORY, HISTORY_SHA, SNAPSHOT_ENV, checkpoint, index_snapshot
from scripts.publish_github_release import GitHub

BASE = Path("baseline/laptops-latest.json")
PRIOR_SITE = Path("/tmp/cnb-verified-baseline-site")
BASE_TAG = Path("/tmp/cnb-verified-baseline-assets/selected-release.txt")
DOCS = Path("docs")


def archived_zol(destination=None):
    """Last pre-reset detail checkpoint. Keep original dates, discard obsolete prices."""
    url = f"https://raw.githubusercontent.com/{REPO}/{HISTORY}/crawl_state/zol/enriched.jsonl"
    with urllib.request.urlopen(url, timeout=90) as response:
        data = response.read(MAX_BYTES + 1)
    if digest(data) != HISTORY_SHA:
        raise ValueError("wrong historical ZOL checkpoint")
    records = [json.loads(line) for line in data.splitlines()]
    check_rows("ZOL", records, archive=True)
    if destination is not None:
        index_snapshot(data)
        destination.write_bytes(data)
    return [{**row, "price": None, "checkpoint": HISTORY} for row in records if not row.get("crawl_warning")]


def receive(api, directory):
    release_id, sha = os.environ["AWS_RAW_ID"], os.environ["AWS_RAW_SHA256"]
    cycle, producer = os.environ["AWS_RAW_PERIOD"], os.environ["AWS_PRODUCER_SHA"]
    if not re.fullmatch("[1-9][0-9]{0,19}", release_id) or not re.fullmatch("[0-9a-f]{64}", sha):
        raise ValueError("invalid batch reference")
    if not re.fullmatch("[0-9a-f]{40}", producer):
        raise ValueError("invalid producer commit")
    local_tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], text=True).strip()
    refresh = os.getenv("AWS_REFRESH_TAG")
    revision = "main" if refresh else producer
    if api.request("GET", "/commits/" + revision)["commit"]["tree"]["sha"] != local_tree:
        raise ValueError("consumer and producer Git trees differ")
    release = api.request("GET", "/releases/" + release_id)
    if (release["id"] != int(release_id) or release.get("draft") is not True
            or release["tag_name"] != tag(cycle, sha) or release["target_commitish"] != producer
            or len(release["assets"]) != 1 or release["assets"][0]["name"] != ASSET
            or release["assets"][0]["size"] > MAX_BYTES
            or release["assets"][0]["digest"] != "sha256:" + sha):
        raise ValueError("untrusted raw draft or asset")
    download_assets(api, release, [ASSET], directory)
    batch = check_batch((directory / ASSET).read_bytes(), sha, cycle, producer)
    return batch, lineage(batch, sha)


def run(script, *args):
    subprocess.run([sys.executable, "scripts/" + script + ".py", *args], check=True)


def stage(batch, origin, source, frontend, checkpoint=None, *, manufacturer=None):
    payload = json.loads(source.read_bytes())
    payload["aws"] = origin
    payload["crawledAt"] = max(datetime.fromisoformat(row["fetched_at"])
                               for rows in batch["sources"].values() for row in rows).isoformat()
    payload["frontendUpdatedAt"] = frontend
    if manufacturer is not None or "manufacturer" in batch:
        from scripts.oem_documents import enrich
        if manufacturer is None:
            enrich(payload, batch["manufacturer"], batch["period"], batch["commit"])
        else:
            enrich(payload, manufacturer, manufacturer["period"], manufacturer["producer"])
    elif any("manufacturer_evidence" in item for item in payload["items"]):
        from scripts.oem_evidence import apply_columns
        apply_columns(payload, [])
    if checkpoint:
        payload["zolCheckpoint"] = checkpoint
    source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    run("prepare_pages_payload", "--input", source, "--docs-dir", DOCS)


def ensure_checkpoint(directory):
    """A shallow checkout must obtain the same pinned archive before any baseline replay."""
    if not checkpoint():
        snapshot = directory / "verified-zol.jsonl"
        archived_zol(snapshot)
        os.environ[SNAPSHOT_ENV] = str(snapshot.resolve())
        if not checkpoint():
            raise ValueError("missing verified ZOL checkpoint")


def process(batch, origin, directory, frontend, history=()):
    ensure_checkpoint(directory)
    inputs = []
    for name in HOSTS:
        records = batch["sources"].get(name, [])
        if name == "ZOL" and history:
            refreshed = {r["source_url"] for r in records if not r.get("crawl_warning")}
            records = records + [r for r in history if r["source_url"] not in refreshed]
        if records:
            path = directory / (name + ".json")
            path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
            inputs.append(path)
    candidate, output = directory / "candidate.json", directory / "latest.json"
    run("merge_data", *inputs, "--output", candidate, "--rejected-output", directory / "rejected.json",
        "--min-source-records", "50")
    if not json.loads(candidate.read_bytes())["items"]:
        raise ValueError("no eligible observations in this batch")
    run("preserve_publish_baseline", "--candidate", candidate, "--baseline", BASE, "--output", output)
    run("verify_publish_superset", "--baseline", BASE, "--candidate", output)
    run("audit_pages_payload", "--payload", output, "--baseline", BASE)
    stage(batch, origin, output, frontend, HISTORY if history else None)


def process_gap(batch, origin, directory, frontend, prior):
    ensure_checkpoint(directory)
    if digest(BASE.read_bytes()) != batch["baseline_sha256"]:
        raise ValueError("published baseline changed since gap planning")
    output = directory / "linked.json"
    payload, quarantine = revalidate_payload(json.loads(BASE.read_bytes()))
    (directory / "recheck.json").write_text(json.dumps(quarantine), encoding="utf-8")
    # Apply the same reviewed facts as the Pages renderer before counting
    # coverage. A restored curated link must not be credited to this crawl.
    apply_listing_facts(payload)
    stats = attach_links(payload, batch)
    print("verified gap coverage", json.dumps(stats), flush=True)
    payload["generated_at"] = datetime.now(timezone.utc).isoformat()
    output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    run("verify_publish_superset", "--baseline", BASE, "--candidate", output)
    run("audit_pages_payload", "--payload", output, "--baseline", BASE)
    stage(batch, origin, output, frontend, prior.get("zolCheckpoint"))


def replay_brand_pairs(payload, batch):
    """Replay only missing bilingual peers from this exact, already verified AWS batch."""
    if batch.get("kind") != "gap" or not batch["sources"].get("PConline"):
        return
    # A separate view keeps the sealed campaign's counts and receipt untouched.
    view = dict(items=payload["items"], sources=payload["sources"])
    subset = dict(kind="gap", period=batch["period"], sources={"PConline": batch["sources"]["PConline"]})
    stats = attach_links(view, subset, replay_brand_pairs=True)
    if stats["added_links"]:
        payload["sources"] = view["sources"]
        pipeline = payload.setdefault("pipeline", {})
        if "gap" in pipeline:
            pipeline["previous_gap"] = pipeline.pop("gap")
        pipeline["pc_brand_replay"] = dict(period=batch["period"], sha256=payload["aws"]["sha256"],
                                           added=stats["added_links"]["PConline"],
                                           before=stats["multi_before"], after=stats["multi_after"])


def apply_pc_supplement(payload, manufacturer, baseline_tag, planned):
    """Only apply the current inspection. A replay of old OEM pages is never a fresh PC batch."""
    if not manufacturer or "pc_supplement" not in manufacturer:
        return
    if manufacturer.get("baseline") != baseline_tag or manufacturer.get("baseline_sha256") != planned:
        if os.getenv("AWS_OEM_REPLAY_ID"):
            return
        raise ValueError("supplement changed baseline")
    from scripts.pc_inspection import verify
    rows = verify(manufacturer["pc_supplement"], manufacturer["period"])
    view = dict(items=payload["items"], sources=payload["sources"])
    data = dict(kind="gap", period=manufacturer["period"], sources={"PConline":rows})
    stats = attach_links(view, data, new_peers_only=True)
    pipeline = payload["pipeline"]
    if stats["added_links"] and "gap" in pipeline:
        pipeline["previous_gap"] = pipeline.pop("gap")
    payload["sources"] = view["sources"]
    pipeline["pc_supplement"] = stats


def _withdrawal_authorized(entry, allowed_blocks):
    proof = entry.get("native_recheck") or {}
    keyboard_allowed = (
        {k + "_not_confirmed" for k in proof.get("fields", [])
         if k in ("numeric_keypad", "keyboard_backlight")}
        if proof.get("sha256") == HISTORY_SHA else set()
    )
    reasons = set(entry.get("reasons") or [])
    return bool(reasons) and reasons <= (keyboard_allowed | allowed_blocks)


def reprocess_listings(batch, origin, directory, frontend, prior, baseline_tag, *, manufacturer=None):
    """Use the verified AWS observation for a reviewed correction without advancing the crawl."""
    payload = json.loads(BASE.read_bytes())
    if (origin != payload.get("aws") or origin != prior.get("aws")
            or digest(BASE.read_bytes()) != prior.get("latestSha256")):
        raise ValueError("listing refresh baseline mismatch")
    # Reapply the exact same archived observations in every subprocess, even
    # with a shallow CI checkout. Never admit a missing keyboard by inference.
    ensure_checkpoint(directory)
    checked, quarantine = revalidate_payload(payload, verified_batch=batch)
    if quarantine:
        allowed_blocks = active_block_reasons()
        for entry in quarantine:
            if not _withdrawal_authorized(entry, allowed_blocks):
                raise ValueError("unproven loss of a published configuration")
        (directory / "recheck.json").write_text(json.dumps(quarantine), encoding="utf-8")
        print("withdrawn baseline configurations", len(quarantine), flush=True)
    replay_brand_pairs(checked, batch)
    apply_pc_supplement(checked, manufacturer, baseline_tag, prior["latestSha256"])
    checked["generated_at"] = datetime.now(timezone.utc).isoformat()
    checked["pipeline"]["reprocessed_from"] = baseline_tag
    source = directory / "reprocessed.json"
    source.write_text(json.dumps(checked, ensure_ascii=False), encoding="utf-8")
    stage(batch, origin, source, frontend, prior.get("zolCheckpoint"), manufacturer=manufacturer)
    latest = DOCS / "data/latest.json"
    run("verify_publish_superset", "--baseline", BASE, "--candidate", latest)
    run("audit_pages_payload", "--payload", latest, "--baseline", BASE)
    # The repository docs folder also contains review notes. Only ship the
    # same public inventory used by the normal hosted processing path.
    manifest = DOCS / "data/manifest.json"
    metadata = json.loads(manifest.read_bytes())
    metadata["assetHashes"] = {name: digest((DOCS / name).read_bytes())
                               for name in sorted(PUBLIC) if name != "data/manifest.json"}
    if metadata["assetHashes"]["data/latest.json"] != metadata["latestSha256"]:
        raise ValueError("listing refresh hash mismatch")
    manifest.write_bytes((json.dumps(metadata, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
    public = directory / "public"
    (public / "data").mkdir(parents=True)
    for name in PUBLIC:
        if (DOCS / name).is_symlink() or not (DOCS / name).resolve().is_relative_to(DOCS.resolve()):
            raise ValueError("unsafe public file")
        shutil.copyfile(DOCS / name, public / name)
    return public


def main():
    token = os.getenv("GITHUB_PAT") or os.getenv("GH_TOKEN") or os.environ["GITHUB_TOKEN"]
    api = GitHub(REPO, token)
    with tempfile.TemporaryDirectory() as scratch:
        directory = Path(scratch)
        batch, origin = receive(api, directory)
        print("verified source counts", origin["counts"], "failed", origin["failed"], flush=True)
        prior = json.loads((PRIOR_SITE / "data/manifest.json").read_bytes())
        previous = prior.get("aws", {})
        baseline_tag = BASE_TAG.read_text().strip()
        output_tag = "cnb-data-" + tag(origin["period"], origin["sha256"])
        replay = origin == previous and baseline_tag == output_tag
        frontend = max(api.request("GET", "/commits?per_page=1&path=docs/" + filename)[0]
                       ["commit"]["committer"]["date"] for filename in ("index.html", "app.js", "style.css"))
        site = DOCS
        refresh = os.getenv("AWS_REFRESH_TAG")
        if refresh:
            if refresh != baseline_tag or previous != origin or digest(BASE.read_bytes()) != prior["latestSha256"]:
                raise ValueError("frontend refresh requires the exact published batch")
            output_tag += "-ui-" + subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"], text=True).strip()
            replay = False
            # stage() revalidates the original snapshot and audits the refreshed data.
            if os.getenv("REPROCESS_LISTINGS") == "true":
                from scripts.oem_refresh import receive as receive_inspection
                inspection = receive_inspection(api, directory, baseline_tag, prior["latestSha256"],
                                                published=BASE.read_bytes())
                site = reprocess_listings(batch, origin, directory, frontend, prior, baseline_tag,
                                          manufacturer=inspection)
            else:
                ensure_checkpoint(directory)
                stage(batch, origin, BASE, frontend, prior.get("zolCheckpoint"))
        elif replay:
            # A mirror may have failed after the immutable primary release was published.
            shutil.copytree(PRIOR_SITE, DOCS, dirs_exist_ok=True)
        else:
            if previous.get("period", "") >= origin["period"]:
                raise ValueError("refusing stale or conflicting period")
            if batch.get("kind") == "gap":
                process_gap(batch, origin, directory, frontend, prior)
            else:
                process(batch, origin, directory, frontend, archived_zol() if not previous else ())
        if select_release(api, allow_legacy=False)["tag_name"] != baseline_tag:
            raise ValueError("baseline changed during processing")
        if replay:
            api.request("POST", "/actions/workflows/cnb-pages.yml/dispatches",
                        {"ref": "main", "inputs": {"release_tag": output_tag}})
        else:
            run("publish_github_release", "--site-dir", site, "--repo", REPO, "--tag", output_tag,
                "--workflow", "cnb-pages.yml")


if __name__ == "__main__":
    main()
