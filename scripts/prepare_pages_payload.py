#!/usr/bin/env python3
"""Validate release data and stage it with filter config for Pages."""

from __future__ import annotations

import argparse
import json
import hashlib
import os
import subprocess
import urllib.request
from pathlib import Path

try:
    from scripts.audit_pages_payload import audit_payload
    from scripts.catalog_evidence import apply_listing_facts
    from scripts.hardware_blocklist import public_hardware_blocklist
    from scripts.zol_provenance import HISTORY, ARCHIVE_PATH, checkpoint
    from scripts.merge_data import revalidate_payload, enrich_item
except ModuleNotFoundError:
    from audit_pages_payload import audit_payload
    from catalog_evidence import apply_listing_facts
    from hardware_blocklist import public_hardware_blocklist
    from zol_provenance import HISTORY, ARCHIVE_PATH, checkpoint
    from merge_data import revalidate_payload, enrich_item


def enrich_display(payload):
    root = Path(__file__).resolve().parents[1]
    raw = (root / "crawl_state/zol/items.jsonl").read_bytes().replace(b"\r\n", b"\n")
    # Only use the dated snapshot, never label future crawl progress as August quotes.
    if hashlib.sha256(raw).hexdigest() == "2ab23f3a809586170a45622ff46bb54716d8f467570478bc759eb6c2776ad02b":
        catalog = {r["source_url"]: r for r in map(json.loads, raw.splitlines())}
        for item in payload["items"]:
            item.pop("historical_price", None)
            if item.get("price") and item["price"] > 0:
                continue
            url = item.get("source_urls", {}).get("ZOL")
            old = catalog.get(url)
            if (old and old["title"] == item.get("title") and (old.get("price") or 0) > 0
                    and "ZOL" in item["atomic_source_names"]):
                item["historical_price"] = old["price"]
    for item in payload["items"]:
        enrich_item(item)
    if (os.getenv("GITHUB_ACTIONS") == "true" and not os.getenv("LAPTOP_TICKET")) or not payload.get("frontendUpdatedAt"):
        payload["frontendUpdatedAt"] = subprocess.check_output(
            ["git", "log", "-1", "--format=%cI", "--", "docs/app.js", "docs/index.html", "docs/style.css"],
            cwd=root, text=True).strip()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--recheck-report", type=Path, help="Private ledger outside the published site")
    parser.add_argument("--config", default="config/filter_conditions.json")
    parser.add_argument("--docs-dir", default="docs")
    args = parser.parse_args()
    source = Path(args.input)
    original = json.loads(source.read_text(encoding="utf-8"))
    # Manual Pages jobs may use a shallow checkout. Fetch only the same
    # pinned public Git object, never a live product page or a moving ref.
    archived = None
    if (os.getenv("GITHUB_ACTIONS") == "true" and original.get("aws")
            and any(i.get("checkpoint")==HISTORY for i in original["items"]) and not checkpoint()):
        url = f"https://raw.githubusercontent.com/Fatty911/crawl_laptops/{HISTORY}/{ARCHIVE_PATH}"
        with urllib.request.urlopen(url, timeout=90) as response:
            archived = response.read(12*1024*1024+1)
    payload, quarantine = revalidate_payload(original, archive_bytes=archived)
    if args.recheck_report:
        if args.recheck_report.resolve().is_relative_to(Path(args.docs_dir).resolve()):
            raise SystemExit("recheck report cannot go in the public site")
        args.recheck_report.write_text(json.dumps(quarantine, ensure_ascii=False), encoding="utf-8")
    if quarantine:
        # The review ledger belongs with the private input, outside the public site.
        print(f"Rechecked {original['count']} configurations, withheld {len(quarantine)}")
        for reason in sorted({r for row in quarantine for r in row["reasons"]}):
            print(reason, sum(reason in row["reasons"] for row in quarantine))
    errors = audit_payload(payload)
    if errors:
        raise SystemExit("invalid release payload: " + "; ".join(errors))
    apply_listing_facts(payload)
    enrich_display(payload)
    errors = audit_payload(payload)
    if errors:
        raise SystemExit("invalid enriched payload: " + "; ".join(errors))
    docs_data = Path(args.docs_dir) / "data"
    docs_data.mkdir(parents=True, exist_ok=True)
    (docs_data / "latest.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    config["hardware_blocklist"] = public_hardware_blocklist()
    (docs_data / "filter_conditions.json").write_text(
        json.dumps(config, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    source_counts = {
        source: sum(
            source in item.get("atomic_source_names", [])
            for item in payload["items"]
        )
        for source in payload.get("sources", [])
    }
    manifest = {
        "schemaVersion": payload.get("schema_version", 1),
        "updatedAt": payload["generated_at"],
        "rowCount": payload["count"],
        "sourceCounts": source_counts,
        "files": {
            "latestJson": "data/latest.json",
            "filterConditions": "data/filter_conditions.json",
        },
    }
    for field in ("crawledAt", "frontendUpdatedAt", "aws", "zolCheckpoint"):
        if payload.get(field):
            manifest[field] = payload[field]
    manifest["latestSha256"] = hashlib.sha256((docs_data / "latest.json").read_bytes()).hexdigest()
    manifest["filterSha256"] = hashlib.sha256((docs_data / "filter_conditions.json").read_bytes()).hexdigest()
    (docs_data / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(f"prepared {payload['count']} records in {docs_data}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
