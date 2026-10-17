"""首页授权投影、缺失状态与分页不截断汇总的纯单元检查。"""

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import overview as o
from huahai_iot_farm.permissions import OWNER_ONLY, PERMISSION_CODES, route_permission
from huahai_iot_farm.repository import PageRows


def test_new_actions_are_independent_and_list_boundaries_are_strict():
    assert {"members.responsibility_manage", "overview.configure"} <= PERMISSION_CODES
    assert "members.responsibility_manage" not in OWNER_ONLY
    base = "/organizations/company"
    assert (
        route_permission(base + "/members/member/responsibilities", "PUT") == "members.responsibility_manage"
    )
    assert route_permission(base + "/responsibility-resources", "GET") == "members.responsibility_manage"
    assert route_permission(base + "/overview-settings", "PUT") == "overview.configure"
    assert route_permission(base + "/overview", "GET") is None
    assert route_permission(base + "/me/follows", "PUT") is None
    for values in [[], [41206, 41206], [99999], [True]]:
        with pytest.raises(ValidationError):
            o.OverviewSettings(client_command_id=uuid4(), expected_version=0, metric_codes=values)
    unit = uuid4()
    with pytest.raises(ValidationError):
        o.UnitList(client_command_id=uuid4(), expected_version=0, unit_ids=[unit, unit])
    assert o.DEFAULT_METRICS == [41206, 41201, 41202, 41207]
    assert all(isinstance(v["unit"], str) for v in o.metric_options())


def test_missing_reading_never_becomes_zero_or_normal_and_no_new_staleness_threshold():
    now = datetime(2026, 10, 16, tzinfo=UTC)
    old = o.reading_view(
        {
            "metric_code": 41206,
            "value_text": "0",
            "observed_at": "2026-01-01T00:00:00Z",
            "quality": "SUSPECT",
            "calibration_state": "UNVERIFIED",
        },
        now,
    )
    assert old["state"] == "AVAILABLE" and old["value_text"] == "0"
    assert old["quality"] == "SUSPECT" and old["calibration_state"] == "UNVERIFIED"
    assert old["freshness_seconds"] > 100000 and old["freshness_policy"] == "UNCONFIGURED"
    missing = o.reading_view({"metric_code": 41206, "value_text": None, "observed_at": None}, now)
    assert missing["state"] == "NO_DATA" and missing["value_text"] is None
    assert missing["observed_at"] is None and missing["freshness_seconds"] is None
    assert o.unavailable(today_count=0) == {"state": "FORBIDDEN", "today_count": None}


def fake_tx(monkeypatch, permissions, readings=()):
    org, user, membership, station, group, unit_a, unit_b = [uuid4() for _ in range(7)]
    units = [
        {
            "unit_id": uid,
            "station_id": station,
            "group_id": group,
            "name": str(i),
            "unit_type": "POND",
            "status": "ACTIVE",
        }
        for i, uid in enumerate([unit_a, unit_b])
    ]
    permission_set = set(permissions)

    def one(sql, params=()):
        if "member_responsibilities" in sql:
            return {"unit_ids": [unit_a]}
        if "member_follows" in sql:
            return {"unit_ids": [unit_b]}
        if "overview_iot" in sql:
            return {"facts": {"readings": [{**r, "unit_id": unit_a} for r in readings], "alerts": []}}
        raise AssertionError(sql)

    tx = SimpleNamespace(
        org=org,
        actor=user,
        permissions=lambda: permission_set,
        membership=lambda: {"membership_id": membership, "scope_mode": "ALL_COMPANY", "is_reviewer": False},
        one=one,
        page=lambda *args, **kwargs: PageRows(units[:1], "next-real-page", True),
        all=lambda *args, **kwargs: [],
        scope_sql=lambda *args: ("TRUE", []),
        connection=SimpleNamespace(transaction=lambda: nullcontext()),
    )
    monkeypatch.setattr(
        o, "visible_units", lambda tx, **_options: units if permission_set & o.UNIT_READ_PERMISSIONS else []
    )
    monkeypatch.setattr(o, "settings", lambda tx: {"metric_codes": [41206]})
    monkeypatch.setattr(
        o,
        "_production",
        lambda *args: {
            str(unit_a): {"active_cycle_count": 1, "today_event_count": 2, "today_feed_kg": 3},
            str(unit_b): {"active_cycle_count": 1, "today_event_count": 4, "today_feed_kg": 5},
        },
    )
    monkeypatch.setattr(o, "_event_count", lambda *args: 5)
    monkeypatch.setattr(
        o, "_photos", lambda *args: ({}, {"state": "AVAILABLE", "today_count": 13, "unarchived_count": 2})
    )
    monkeypatch.setattr(o, "_inventory", lambda *args: o.unavailable(quantity_kg=None))
    monkeypatch.setattr(o, "_review", lambda *args: o.unavailable(pending_count=None, discrepancy_count=None))
    return tx, unit_a, unit_b


def test_page_size_does_not_truncate_authorized_aggregates_and_same_metric_probes_stay_separate(monkeypatch):
    reading = {
        "metric_code": 41206,
        "point_id": "p1",
        "gateway_id": "g",
        "channel_id": "c1",
        "observed_at": "2026-10-16T00:00:00Z",
        "value_text": "4.2",
    }
    tx, _, _ = fake_tx(
        monkeypatch,
        {"production.read", "iot.telemetry.read"},
        [reading, {**reading, "point_id": "p2", "channel_id": "c2", "value_text": "7.1"}],
    )
    response = o.read(tx, iot_enabled=True)
    assert (
        response["coverage"]["selected_unit_count"] == 2 and response["coverage"]["returned_unit_count"] == 1
    )
    assert response["units"]["next_cursor"] == "next-real-page" and response["units"]["has_more"]
    assert response["modules"]["production"]["today_feed_kg"] == 8
    assert response["modules"]["production"]["today_event_count"] == 5
    values = response["units"]["items"][0]["telemetry"]["items"]
    assert [v["value_text"] for v in values] == ["4.2", "7.1"], "no averaging of separate probes"
    assert response["modules"]["alerts"]["state"] == "FORBIDDEN"
    assert response["modules"]["alerts"]["total"] is None


def test_photo_only_company_overview_keeps_company_photo_scope_and_hides_production(monkeypatch):
    tx, _, _ = fake_tx(monkeypatch, {"photos.read"})
    tx.page = lambda *args, **kwargs: PageRows([], None, False)
    response = o.read(tx)
    assert response["coverage"]["authorized_unit_count"] == 0
    assert response["modules"]["photos"]["today_count"] == 13
    assert response["modules"]["production"]["today_feed_kg"] is None
    assert response["modules"]["telemetry"]["state"] == "FORBIDDEN"
    assert response["units"]["items"] == []


@pytest.mark.parametrize("reviewer", [False, True])
def test_discrepancy_count_explicitly_labels_own_or_authorized_records(reviewer):
    tx = SimpleNamespace(
        org=uuid4(),
        actor=uuid4(),
        visible_record_sql=lambda *_: ("TRUE", []),
        membership=lambda: {"is_reviewer": reviewer},
        one=lambda *_: {"n": 0},
    )
    result = o._review(tx, {"production.read", "records.review"}, [uuid4()], False, [])
    assert result["visibility_scope"] == ("AUTHORIZED_RECORDS" if reviewer else "OWN_RECORDS")
    assert result["discrepancy_count"] == 0
    assert result["pending_count"] == (0 if reviewer else None)
