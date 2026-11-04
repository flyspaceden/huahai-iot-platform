"""生产读取被显式拒绝时，现场写与旧命令重放不能成为历史来源读取入口。"""

from pathlib import Path
from uuid import uuid4

import psycopg
from test_farm_postgres import ORG_PATH, I, command, post, stock
from test_farm_postgres import clients as clients
from test_farm_postgres import database as database
from test_formulas_postgres import make_actor as make_actor
from test_formulas_postgres import template


def assert_restricted(data):
    assert data["source_intakes"] == []
    assert data["source_context"] == {"state": "RESTRICTED", "reason_code": "PRODUCTION_READ_FORBIDDEN"}
    source_rows = [row for row in data["calculation_snapshots"] if row["scope"] == "SOURCE_INTAKE"]
    assert len(source_rows) == 2, "only the configured field count is visible, never the source count"
    for row in source_rows:
        assert row["intake_id"] is None and row["source"] is None and row["inputs"] == []
        assert all(
            row[key] is None
            for key in ["calculated_value", "corrected_value", "effective_value", "correction_reason"]
        )
        assert row["error_code"] == "PRODUCTION_READ_FORBIDDEN"
        assert "unverified_corrections" not in row


def test_write_without_read_preserves_own_manual_reference_but_no_source_lookup(clients, make_actor):
    tid, version = template(clients["admin"])
    s, _ = stock(clients)
    write_only, _ = make_actor(denied=["production.read"])
    body = command(
        event_type="OBSERVATION",
        cycle_id=s["cycle_id"],
        occurred_at="2026-10-15T10:00:00+08:00",
        template_ref={"template_id": tid, "version": version},
        extra_values={"rate": "2"},
        calculation_corrections=[
            {
                "field_key": "recordReference",
                "intake_id": None,
                "corrected_value": "9",
                "reason": "本次手工参考校正",
            },
            {
                "field_key": "sourceReference",
                "intake_id": str(uuid4()),
                "corrected_value": "7",
                "reason": "离线原输入待核验",
            },
        ],
    )
    data = post(write_only, "/production/events", body)
    assert_restricted(data)
    record = next(row for row in data["calculation_snapshots"] if row["scope"] == "RECORD")
    assert (record["calculated_value"], record["corrected_value"]) == ("4.000", "9.000")
    assert write_only.get(ORG_PATH + f"/records/{data['record_id']}").status_code == 403
    stored = clients["admin"].get(ORG_PATH + f"/records/{data['record_id']}").json()["data"]
    source = next(row for row in stored["calculation_snapshots"] if row["field_key"] == "sourceReference")
    assert source["calculated_value"] is None and source["corrected_value"] is None
    assert source["unverified_corrections"][0]["corrected_value"] == "7", (
        "own submitted value retained as unverified audit input only"
    )
    assert clients["farmer"].get(ORG_PATH + f"/records/{s['record_id']}").status_code == 200


def test_previously_successful_post_replay_rechecks_current_read_permission(clients, make_actor):
    tid, version = template(clients["admin"])
    s, _ = stock(clients)
    post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="SUPPLEMENT",
            cycle_id=s["cycle_id"],
            batch_id=s["batch_id"],
            count="10",
            occurred_at="2026-10-15T09:00:00+08:00",
        ),
    )
    actor, membership = make_actor()
    body = command(
        event_type="OBSERVATION",
        cycle_id=s["cycle_id"],
        occurred_at="2026-10-15T10:00:00+08:00",
        template_ref={"template_id": tid, "version": version},
        extra_values={"rate": "2"},
    )
    original = post(actor, "/production/events", body)
    assert len(original["source_intakes"]) == 2
    assert len(original["calculation_snapshots"]) == 5
    root = Path(__file__).resolve().parents[2]
    with psycopg.connect((root / ".local/farm-dev/owner-dsn").read_text()) as connection:
        assert connection.info.dbname == "huahai_farm_local_20261015"
        connection.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,"
            "permission_code,allowed,updated_by) VALUES(%s,%s,'production.read',false,"
            "(SELECT user_id FROM farm.company_memberships WHERE membership_id=%s))",
            (I["organization_id"], membership, membership),
        )
    replay = post(actor, "/production/events", body)
    assert replay["replayed"] and replay["record_id"] == original["record_id"]
    assert_restricted(replay)
    assert (
        next(row for row in replay["calculation_snapshots"] if row["scope"] == "RECORD")["calculated_value"]
        == "4.000"
    )
    assert actor.get(ORG_PATH + f"/sync/receipts/{body['client_command_id']}").status_code == 403
