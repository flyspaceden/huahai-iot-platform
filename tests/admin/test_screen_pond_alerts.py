"""纯屏端聚合测试，不连接数据库或通知服务。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from huahai_iot_admin import screen_pond_alerts as screen
from huahai_iot_farm.repository import FarmError

COVERAGE = (
    "unknown_sensor_units",
    "unconfigured_units",
    "standard_incomplete_units",
    "standard_conflict_units",
)
USER = SimpleNamespace(user_id="admin-user")


def page(count=0):
    return {
        "items": [],
        "has_more": False,
        "location_context": {"base_count": 1, "single_base": True, "base_name": "基地"},
        "health": {
            "evaluation_state": "RUNNING",
            "last_evaluated_at": "2026-10-20T01:00:00+00:00",
            "monitored_units": 2,
            "units_without_sensors": 1,
            "stale_units": 0,
            "rule_count": 3,
            **dict.fromkeys(COVERAGE, count),
        },
    }


def service(monkeypatch, pages, *, linked=True):
    calls = []

    def run(actor, organization_id, callback):
        calls.append((actor, organization_id))
        result = pages[organization_id]
        if isinstance(result, Exception):
            raise result
        return callback(result)

    monkeypatch.setattr(screen.alert_view, "center", lambda tx, **_: tx)
    monkeypatch.setattr(screen.alert_presentation, "present", lambda tx, value: value)
    return SimpleNamespace(
        repository=SimpleNamespace(
            linked_actor=Mock(return_value={"user_id": "farm-user"} if linked else None)
        ),
        run=run,
        calls=calls,
    )


def stations(*pairs):
    return [SimpleNamespace(organization_id=organization, station_id=base) for organization, base in pairs]


def test_complete_coverage_sums_only_supplied_company_station_scopes(monkeypatch):
    current = service(monkeypatch, {"a": page(2), "b": page(3)})
    result = screen.read(current, USER, stations(("a", "a1"), ("a", "a2"), ("b", "b1")))
    assert {key: result["health"][key] for key in COVERAGE} == dict.fromkeys(COVERAGE, 5)
    assert result["health"]["monitored_units"] == 4
    assert result["health"]["evaluation_state"] == "RUNNING"
    assert current.calls == [
        ({"user_id": "farm-user", "organization_id": "a", "admin_user_id": USER.user_id,
          "iam_stations": ["a1", "a2"], "screen_surface": True}, "a"),
        ({"user_id": "farm-user", "organization_id": "b", "admin_user_id": USER.user_id,
          "iam_stations": ["b1"], "screen_surface": True}, "b"),
    ]
    assert result["read_only"] is True


@pytest.mark.parametrize("key", COVERAGE)
@pytest.mark.parametrize("value", [None, -1, True, "2", 2.0, "missing"])
def test_unknown_or_invalid_company_coverage_cannot_be_reported_as_zero_or_partial_sum(
    monkeypatch, key, value
):
    old = page()
    if value == "missing":
        old["health"].pop(key)
    else:
        old["health"][key] = value
    current = service(monkeypatch, {"a": page(2), "b": old})
    health = screen.read(current, USER, stations(("a", "a1"), ("b", "b1")))["health"]
    assert health[key] is None
    assert all(health[other] == 2 for other in COVERAGE if other != key)
    assert health["monitored_units"] == 4


def test_verified_zero_is_preserved(monkeypatch):
    current = service(monkeypatch, {"a": page()})
    health = screen.read(current, USER, stations(("a", "a1")))["health"]
    assert all(health[key] == 0 for key in COVERAGE)


def test_empty_scope_keeps_coverage_unknown_without_running_company_reads(monkeypatch):
    current = service(monkeypatch, {})
    result = screen.read(current, USER, [])
    assert result["items"] == []
    assert result["health"]["evaluation_state"] == "NOT_STARTED"
    assert all(result["health"][key] is None for key in COVERAGE)
    assert current.calls == []


def test_unlinked_account_reads_as_screen_account_and_refusal_keeps_coverage_unknown(monkeypatch):
    # 没有业务身份：走大屏幕账号事务（库按电脑会话核对）；不是大屏幕账号被拒时同原来一样“未关联”
    current = service(monkeypatch, {"a": FarmError("SCOPE_FORBIDDEN", "无权读取", 403)}, linked=False)
    result = screen.read(current, USER, stations(("a", "a1")))
    assert result["items"] == [] and result["health"]["label"] == "未关联塘口预警权限"
    assert all(result["health"][key] is None for key in COVERAGE)
    assert current.calls == [({"user_id": None, "organization_id": "a", "admin_user_id": USER.user_id,
                               "iam_stations": ["a1"], "screen_account": True}, "a")]


@pytest.mark.parametrize("status", [401, 403, 404])
def test_unavailable_company_permissions_do_not_supply_fabricated_coverage(monkeypatch, status):
    current = service(monkeypatch, {"a": FarmError("SCOPE_FORBIDDEN", "无权读取", status)})
    health = screen.read(current, USER, stations(("a", "a1")))["health"]
    assert all(health[key] is None for key in COVERAGE)
    assert health["evaluation_state"] == "NOT_STARTED"


def test_server_failure_is_not_replaced_with_zero_coverage(monkeypatch):
    current = service(monkeypatch, {"a": FarmError("INTERNAL_ERROR", "读取失败", 500)})
    with pytest.raises(FarmError, match="读取失败"):
        screen.read(current, USER, stations(("a", "a1")))
