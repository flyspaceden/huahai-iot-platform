"""Nitrogen references must not masquerade as device facts or change warning rules."""

import json
import subprocess
from pathlib import Path

from huahai_iot_admin.pathogen_knowledge import CATALOG

ROOT = Path(__file__).parents[1]


def test_five_files_are_traced_and_duplicate_tables_are_reference_only():
    ids = {s["id"] for s in CATALOG["sources"]}
    added = [
        s
        for s in CATALOG["sources"]
        if s["id"].startswith("user-ammonia") or s["id"] == "user-nitrogen-cycle"
    ]
    assert len(added) == 5 and all(len(s["sha256"]) == 64 for s in added)
    topics = CATALOG["environment_topics"]
    assert len(topics) == 5
    for topic in topics:
        assert set(topic["sources"]) <= ids
        for table in topic["tables"]:
            assert set(table["sources"]) <= ids
            assert all(len(row) == len(table["columns"]) for row in table["rows"])
            assert table["note"]
    tables = {t["id"]: t for topic in topics for t in topic["tables"]}
    assert tables["appendix-a2"]["rows"][-1] == ["30℃", "2.5", "0.81", "0.27", "0.099", "0.045"]
    assert len(tables["user-conditions"]["rows"]) == 4
    assert "sensor-error" not in tables
    assert all(t["id"] != "ammonia-sensor" for t in topics)
    assert CATALOG["reference_rules_policy"]["enabled"] is False
    assert len(CATALOG["reference_rules"]) == 5
    for rule in CATALOG["reference_rules"]:
        assert rule["enabled"] is False and rule["status"] == "DRAFT_REVIEW_REQUIRED"
        assert set(rule["sources"]) <= ids
        assert rule["required_inputs"] and rule["trigger"] and rule["checks"]
    first = CATALOG["reference_rules"][0]["reference_limit"]
    assert first["value"] == 0.02 and first["unit"] == "mg/L，以NH3计"
    assert not any(s["id"] == "renke-ammonia-spec" for s in CATALOG["sources"])


def test_existing_pathogen_rules_and_demo_measurements_are_unchanged():
    old = json.loads(
        subprocess.check_output(
            ["git", "show", "e14a911:src/huahai_iot_admin/data/pathogen_knowledge.json"], cwd=ROOT
        )
    )
    assert CATALOG["entries"] == old["entries"]
    old_demo = json.loads(
        subprocess.check_output(["git", "show", "e14a911:admin-web/src/pathogenDemoData.json"], cwd=ROOT)
    )
    demo = json.loads((ROOT / "admin-web/src/pathogenDemoData.json").read_text())

    def without_version(v):
        if isinstance(v, dict):
            return {k: without_version(value) for k, value in v.items() if k != "knowledge_version"}
        if isinstance(v, list):
            return [without_version(value) for value in v]
        return v

    assert without_version(demo) == without_version(old_demo)
    assert demo["knowledge_version"] == CATALOG["version"] and demo["data_truth"] == "TEST_ONLY"
    assert all(
        step["assessment"]["knowledge_version"] == CATALOG["version"]
        for s in demo["scenarios"]
        for step in s["steps"]
    )
