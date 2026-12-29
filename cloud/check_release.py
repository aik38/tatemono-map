#!/usr/bin/env python3
"""Publish a verified HEAD independently of source job health; verify Web after deployment."""
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import os
from urllib.request import Request, urlopen


def validate_weekly_audit(report, head, generation, *, now=None):
    """Only accept the current cycle's audit of this exact immutable HEAD.
    Web mismatch and source execution failure do not invalidate a clean DB.
    Missing or nonzero DB/retention evidence, however, fails closed.
    """
    now = (now or datetime.now(ZoneInfo("Asia/Tokyo"))).astimezone(ZoneInfo("Asia/Tokyo"))
    target = (now - timedelta(days=(now.weekday() - 3) % 7)).date().isoformat()
    a = report.get("source_publication") or {}
    if (report.get("target_thursday_jst") != target
            or a.get("scheduled_audit_thursday_jst") != target
            or a.get("head_run_id") != head["run_id"]
            or a.get("head_generation") != generation
            or a.get("master_sha256") != head["master"]["sha256"]
            or a.get("public_sha256") != head["public"]["sha256"]
            or a.get("public_counts") != head["report"]["public_counts"]
            or a.get("master_integrity") != "ok" or a.get("public_integrity") != "ok"):
        raise ValueError("weekly_audit_head_or_integrity_mismatch")
    sources = a.get("sources") or {}
    if set(sources) != {"Ulucks", "RealPro", "Mansion Review"}:
        raise ValueError("weekly_audit_sources_missing")
    for row in sources.values():
        if any(type(row.get(k)) is not int or row[k] != 0 for k in (
            "public_db_missing_buildings", "public_db_summary_mismatches",
            "verified_scope_retained_rows"
        )):
            raise ValueError("weekly_audit_rental_db_mismatch")
    sale = a.get("mansion_review_sale") or {}
    if any(type(sale.get(k)) is not int or sale[k] != 0 for k in (
        "public_db_missing_sale_summaries", "public_db_sale_summary_mismatches"
    )):
        raise ValueError("weekly_audit_sale_db_mismatch")


def main():
    enabled = os.environ.get("CLOUD_ENABLED") == "true"
    event = os.environ["EVENT_NAME"]
    build = event != "schedule"  # normal code pushes retain existing Pages behavior
    head = None
    if enabled:
        from tatemono_map.cloud.fetch_public import validate_collection_proof
        from tatemono_map.cloud.storage import GCSStore, validate_head
        head, generation = GCSStore(os.environ["GCP_BUCKET"]).read_head()
        validate_head(head)
        validate_collection_proof(head["report"])
        if event == "schedule":
            validate_weekly_audit(json.loads(Path(os.environ["WEEKLY_AUDIT_PATH"]).read_text()), head, generation)
            build = True
            try:
                request = Request("https://www.tatemono-map.com/cloud_release.json", headers={"Cache-Control": "no-cache"})
                with urlopen(request, timeout=30) as response:
                    live = json.load(response)
                build = live.get("run_id") != head["run_id"] or live.get("public_sha256") != head["public"]["sha256"]
                if not build:
                    from tatemono_map.cloud.verify_public import verify_site
                    expected = {**live, "proof": head["report"]["proof"], "counts": head["report"]["public_counts"]}
                    build = True
                    verify_site(expected, attempts=1)
                    build = False
            except Exception:
                pass  # missing production marker requires the first cloud publish
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"build={str(build).lower()}\n")
        if head:
            output.write(f"release_id={head['run_id']}\npublic_sha256={head['public']['sha256']}\n")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("cloud release check failed; Pages unchanged") from None
