from datetime import datetime
from zoneinfo import ZoneInfo
import pytest
from cloud.check_release import validate_weekly_audit

NOW = datetime(2026, 12, 25, 7, tzinfo=ZoneInfo("Asia/Tokyo"))

def fixture():
    head = {"run_id": "r", "master": {"sha256": "m"}, "public": {"sha256": "p"}, "report": {"public_counts": {"buildings": 10}}}
    row = {"public_db_missing_buildings": 0, "public_db_summary_mismatches": 0, "verified_scope_retained_rows": 0}
    report = {"target_thursday_jst": "2026-12-24", "overall": "attention_required",
              "issues": ["RealPro:failed", "source_publication:attention_required"],
              "source_publication": {"scheduled_audit_thursday_jst": "2026-12-24",
                 "head_run_id": "r", "head_generation": 7, "master_sha256": "m", "public_sha256": "p",
                 "public_counts": {"buildings": 10}, "master_integrity": "ok", "public_integrity": "ok",
                 "sources": {k: dict(row, public_db_and_web_match=False) for k in ("Ulucks", "RealPro", "Mansion Review")},
                 "mansion_review_sale": {"public_db_missing_sale_summaries": 0, "public_db_sale_summary_mismatches": 0},
                 "production_web": {"status": "unverified"}}}
    return report, head

def test_partial_health_and_unpublished_web_do_not_block_safe_head():
    report, head = fixture()
    validate_weekly_audit(report, head, 7, now=NOW)

@pytest.mark.parametrize("field,value", [("head_generation", 8), ("master_integrity", "failed"),
    ("public_sha256", "wrong"), ("scheduled_audit_thursday_jst", "2026-12-17")])
def test_unverified_head_is_rejected(field, value):
    report, head = fixture()
    report["source_publication"][field] = value
    with pytest.raises(ValueError):
        validate_weekly_audit(report, head, 7, now=NOW)

@pytest.mark.parametrize("field,value", [("public_db_summary_mismatches", 1), ("verified_scope_retained_rows", 1),
                                        ("public_db_missing_buildings", None)])
def test_db_quality_issue_is_rejected(field, value):
    report, head = fixture()
    report["source_publication"]["sources"]["RealPro"][field] = value
    with pytest.raises(ValueError):
        validate_weekly_audit(report, head, 7, now=NOW)
