#!/usr/bin/env python3
"""Fail if a proposed payload drops an eligible published identity."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

try:
    from scripts.merge_data import build_identity_key, meets_publish_requirements, compatible_sku, revalidate_payload
except ModuleNotFoundError:
    from merge_data import build_identity_key, meets_publish_requirements, compatible_sku, revalidate_payload


def identities(payload: dict[str, Any], eligible_only: bool = False) -> set[str]:
    result = set()
    for item in payload.get("items", []):
        if eligible_only and not meets_publish_requirements(item)[0]:
            continue
        # Recompute with the current identity schema so a deliberate identity
        # migration does not look like a total publish shrink merely because
        # the persisted hash values were produced by an older algorithm.
        result.add(build_identity_key(item))
    return result


def missing_configurations(baseline, candidate):
    """One distinct eligible successor per earlier SKU, including its original links."""
    by_model = {}
    for item in candidate["items"]:
        if meets_publish_requirements(item)[0]:
            by_model.setdefault(build_identity_key(item), []).append(item)
    consumed = set()
    missing = []
    for old in baseline["items"]:
        links = old.get("source_urls", {})
        matches = [row for row in by_model.get(build_identity_key(old), [])
                   if compatible_sku(old, row) and id(row) not in consumed
                   and all(not url or row.get("source_urls", {}).get(source) == url
                           for source, url in links.items())
                   and all(not old.get(key) or row.get(key) for key in
                           ("memory_gb", "storage_gb", "gpu", "resolution", "refresh_rate", "screen_size"))
                   and (old.get("dedicated_gpu") is None or row.get("dedicated_gpu") is not None
                        or row.get("gpu_conflict"))]
        if len(matches) != 1:
            missing.append(build_identity_key(old))
        else:
            consumed.add(id(matches[0]))
    return missing


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args()
    baseline_path = Path(args.baseline)
    if not baseline_path.exists() or baseline_path.stat().st_size == 0:
        print("no baseline release; superset check skipped for first publication")
        return 0
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    candidate = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
    eligible, quarantine = revalidate_payload(baseline)
    if len(candidate["items"]) < eligible["count"]:
        print("publish shrink detected: eligible row count regressed", file=sys.stderr)
        return 2
    missing = missing_configurations(eligible, candidate)
    if missing:
        print(f"publish shrink detected: {len(missing)} missing or ambiguous configurations", file=sys.stderr)
        return 2
    print(f"superset verified: {eligible['count']} configurations, {len(quarantine)} no longer eligible")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
