#!/usr/bin/env python3
"""Preserve all eligible identities from the previously published payload."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
from typing import Any

try:
    from scripts.merge_data import (build_identity_key, build_payload, compatible_sku,
                                    meets_publish_requirements, merge_records, revalidate_payload)
except ModuleNotFoundError:
    from merge_data import (build_identity_key, build_payload, compatible_sku,
                            meets_publish_requirements, merge_records, revalidate_payload)


def preserve(candidate: dict[str, Any], baseline: dict[str, Any] | None) -> dict[str, Any]:
    eligible, quarantine = revalidate_payload(baseline or {"items": []})
    candidate_items = [deepcopy(row) for row in candidate.get("items", [])
                       if meets_publish_requirements(row)[0]]
    # The same listing can offer multiple versions. Consume a historical SKU
    # only after unambiguous, bidirectional matching, never by URL alone.
    links = {}
    for i, previous in enumerate(eligible["items"]):
        for source, url in previous.get("source_urls", {}).items():
            if url and source in previous.get("atomic_source_names", []):
                links.setdefault((build_identity_key(previous), source, url), set()).add(i)
    matches, owners = {}, {}
    for j, item in enumerate(candidate_items):
        key = build_identity_key(item)
        matches[j] = set()
        for source, url in item.get("source_urls", {}).items():
            for i in links.get((key, source, url), ()):
                if compatible_sku(eligible["items"][i], item):
                    matches[j].add(i)
                    owners.setdefault(i, set()).add(j)

    replaced = set()
    for j, indexes in matches.items():
        if len(indexes) != 1:
            continue
        i = next(iter(indexes))
        if len(owners[i]) != 1:
            continue
        previous, item = eligible["items"][i], candidate_items[j]
        for peer, link in previous["source_urls"].items():
            if link and peer in previous["atomic_source_names"]:
                item["source_urls"].setdefault(peer, link)
        item["atomic_source_names"] = sorted(set(item["atomic_source_names"]) | set(item["source_urls"]))
        replaced.add(i)
    eligible_baseline = [item for i, item in enumerate(eligible["items"]) if i not in replaced]
    merged, rejected = merge_records([*candidate_items, *eligible_baseline])
    payload = build_payload(merged, rejected)
    if quarantine:
        payload["pipeline"]["baseline_recheck"] = eligible["pipeline"]["baseline_recheck"]
    payload["pipeline"]["candidate_count"] = len(candidate_items)
    payload["pipeline"]["baseline_count"] = len(eligible_baseline)
    payload["pipeline"]["preserved_count"] = len(
        {item["identity_key"] for item in merged}
        - {item["identity_key"] for item in candidate_items}
    )
    return payload


def read_payload(path: Path) -> dict[str, Any] | None:
    if not path.exists() or path.stat().st_size == 0:
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    baseline = read_payload(Path(args.baseline))
    result = preserve(read_payload(Path(args.candidate)) or {"items": []}, baseline)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if baseline:
        _, rejected = revalidate_payload(baseline)
        output.with_suffix(".recheck.json").write_text(json.dumps(rejected), encoding="utf-8")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"baseline={result['pipeline']['baseline_count']} "
        f"candidate={result['pipeline']['candidate_count']} "
        f"published={result['count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
