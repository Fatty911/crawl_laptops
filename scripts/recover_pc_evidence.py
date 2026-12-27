"""Offline recovery from accepted PConline batches and checked, dated product pages.

Run with python -m scripts.recover_pc_evidence. The caller supplies the verified
Release baseline and private archive. Neither source is modified or uploaded.
"""
import argparse
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path

from scripts import crawl_pconline as pc
from scripts.audit_pages_payload import audit_payload
from scripts.aws_batch import ASSET, check_batch, lineage, tag, digest
from scripts.gap_evidence import attach_links, native_detail, _title_agrees
from scripts.merge_data import revalidate_payload, utc_now
from scripts.pc_reviewed import PRODUCT, observations
from scripts.pc_series import valid_proof
from scripts.verify_publish_superset import missing_configurations


def archived_rows(folder):
    state = json.loads((folder / "receipt.json").read_bytes())
    origin = state["origin"]
    data = (folder / ASSET).read_bytes()
    sha = digest(data)
    batch = check_batch(data, origin["sha256"], folder.name, origin["producer"])
    if (state["phase"] != "accepted" or state["period"] != folder.name or state["delivery"] != "verified"
            or state["published"] != "cnb-data-" + tag(folder.name, sha)
            or origin != lineage(batch, sha) or batch.get("kind") != "gap"):
        raise ValueError("unverified gap archive")
    return sha, batch["sources"].get("PConline", [])


def reviewed_rows(cards):
    for url, fact in observations().items():
        # A current manual check must refer to an observed listing. Do not copy
        # its earlier price, eligibility, warning, timestamp or historical rank.
        if fact.get("disputed_pair"):
            continue
        series = fact.get("series_proof")
        # A checked native series card can supply a second discovery path
        # when there is no ranking record, but cannot override a changed title.
        if url in cards and cards[url] != fact["title"]:
            continue
        if not series and url not in cards:
            continue
        title = fact["title"]
        row = dict(pc.title_fields(title), title=title, model=title, source="PConline",
                   atomic_source_names=["PConline"], source_url=url, spec_url=url[:-5] + "_detail.html",
                   source_product_id=PRODUCT.fullmatch(url)[1], brand=pc.infer_brand(title),
                   fetched_at=fact["checked_at"], price=fact["price"], price_url=url[:-5] + "_detail.html",
                   price_checked_at=fact["checked_at"], detail_sha256=fact["detail_sha256"], gap_target=True)
        if series:
            row.update(series_proof=series, series_url=fact["series_url"], detail_title=fact["detail_title"])
            if not valid_proof(row):
                raise ValueError("inconsistent series evidence")
        pc.apply_detail_specs(row, fact["specs"])
        if not native_detail("PConline", row) or not _title_agrees(row, complete=True):
            continue
        yield row


def coverage(items):
    return dict(total=len(items), zol_only=sum(r["atomic_source_names"] == ["ZOL"] for r in items),
                pconline=sum(bool(r["source_urls"].get("PConline")) for r in items),
                corroborated=sum(r.get("multi_verified") is True for r in items))


def recover(original, archive):
    baseline, rejected = revalidate_payload(original)
    if rejected or audit_payload(baseline):
        raise ValueError("expected a complete, eligible baseline")
    current = deepcopy(baseline)
    if not current.get("items") or len(current["items"]) < 50:
        raise ValueError("incomplete publication baseline")
    source = original["aws"]
    window_end = datetime.strptime(source["period"], "%Y%m%d")
    cards, reports = {}, []
    original_gap = current["pipeline"].get("gap")
    if original_gap is None or original_gap.get("period") != source["period"]:
        raise ValueError("recovery requires the verified scheduled gap release")
    for folder in sorted(archive.iterdir()):
        if not folder.is_dir() or not folder.name.isdecimal() or len(folder.name) != 8:
            continue
        if not 0 <= (window_end - datetime.strptime(folder.name, "%Y%m%d")).days <= 45:
            continue
        sha, rows = archived_rows(folder)
        if folder.name == source["period"] and sha != source["sha256"]:
            raise ValueError("archive tip differs from release")
        cards.update({r["source_url"]: r["title"] for r in rows})
        # Historic rows can flesh out an existing link, but cannot create one.
        owners = {r["source_urls"].get("PConline") for r in current["items"]}
        linked = [r for r in rows if r["source_url"] in owners]
        stats = attach_links(current, dict(period=folder.name, sources={"PConline": linked}))
        if stats["added_links"]:
            raise ValueError("historic evidence must not add links")
        reports.append(dict(period=folder.name, sha256=sha, matched_urls=len(linked),
                            refreshed=stats["refreshed"], rebuilt=stats["rebuilt"]))
    if not reports or reports[-1]["period"] != source["period"]:
        raise ValueError("missing current source snapshot")
    checked = list(reviewed_rows(cards))
    stats = attach_links(current, dict(period=source["period"], sources={"PConline": checked}))
    # Preserve the sealed batch receipt as historical data. Keep this separate
    # from a new scheduled crawl and never advance the producer's period.
    current["pipeline"].pop("gap", None)
    current["pipeline"]["last_scheduled_gap"] = original_gap
    current["pipeline"]["pc_recovery"] = dict(
        before=coverage(original["items"]), eligible=coverage(baseline["items"]),
        after=coverage(current["items"]), archives=reports, checked=stats["by_source"]["PConline"],
        last_check=max((r["fetched_at"] for r in checked), default=None))
    if (current["count"] != original["count"] or audit_payload(current, baseline)
            or missing_configurations(baseline, current)):
        raise ValueError("backfill failed published configuration checks")
    for old, new in zip(baseline["items"], current["items"]):
        if any(old.get(key) != new.get(key) for key in (
                "identity_key", "source_url", "cpu", "numeric_keypad", "keyboard_backlight",
                "cpu_voltage_type", "official_verified", "publish_eligible")):
            raise ValueError("backfill changed admission evidence")
    current["generated_at"] = utc_now()
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.resolve() == args.input.resolve() or args.output.resolve().is_relative_to(args.archive.resolve()):
        raise ValueError("output must be separate from the immutable inputs")
    original = args.input.read_bytes()
    current = recover(json.loads(original), args.archive)
    report = current["pipeline"]["pc_recovery"]
    report["baseline_sha256"] = digest(original)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(current, handle, ensure_ascii=False)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
