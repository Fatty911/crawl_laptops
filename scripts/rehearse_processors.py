"""Replay an existing frozen batch on one CI provider. No public promotion path."""

import argparse
import json
from pathlib import Path
import time

from scripts.aws_batch import ASSET, atomic, check_batch, digest, lineage
from scripts.processor_routes import ROOT, advance, freeze, routes, save_bytes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=routes())
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--state", type=Path, default=Path("/var/lib/crawl-laptops"))
    args = parser.parse_args()
    raw = args.snapshot.read_bytes()
    batch = json.loads(raw)
    sha = digest(raw)
    origin = lineage(check_batch(raw, sha, batch["period"], batch["commit"]), sha)
    tree = (ROOT / "TREE").read_text().strip()
    folder = args.state / "rehearsal" / tree / sha / args.platform
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    save_bytes(folder / ASSET, raw)
    job, key = freeze(folder, args.state / "baseline", batch["commit"], tree,
                      (ROOT / "FRONTEND").read_text().strip(), rehearsal=True)
    ledger = folder / "ledger.json"
    state = json.loads(ledger.read_bytes()) if ledger.exists() else {}
    for _ in range(60):
        files = advance(folder, state, lambda: atomic(ledger, state), job, key, origin, [args.platform])
        if files:
            payload = json.loads(files["data/latest.json"])
            print("Rehearsal verified", args.platform, state["winner"]["id"],
                  len(payload["items"]), digest(json.dumps(payload["items"], sort_keys=True).encode()))
            return
        time.sleep(15)
    raise RuntimeError("check the recorded ticket before resuming")


if __name__ == "__main__":
    main()
