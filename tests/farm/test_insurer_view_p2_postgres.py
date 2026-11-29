"""保险查看层第 2 期补强（insurer_access.view / view_by_company）：失效单元去掉继续、缺权限码一律 404、
also 只并开了的种类、widen 放到同公司同种类、page 设分页。
前提：本地专用测试库（已执行 070–074）。场景用 insurer_scene 的 ins。"""

import pytest
from insurer_scene import grant, ins, platform, repository, revoke, scene  # noqa: F401

BASIC = ["PROFILE", "READINGS", "DEVICES", "WEATHER"]


@pytest.fixture
def service(tmp_path):
    from huahai_iot_farm.service import FarmService

    return FarmService(
        repository(), private_storage_root=tmp_path,
        load_alert_provider_from_environment=False, load_alert_channels_from_environment=False,
    )


def _actor(ins):  # noqa: F811
    return {"user_id": ins.person}


def test_view_by_company_drops_stale_units(ins, service, monkeypatch):  # noqa: F811
    from huahai_iot_farm import insurer_access

    grant(ins, [ins.pond_a], BASIC)
    stale = grant(ins, [ins.pond_b], BASIC)
    calls = []
    original = service.run

    def run(actor, org, operation, **kw):
        calls.append(org)
        if len(calls) == 2:  # 第二次事务（按公司读）开始前收回 pond_b
            revoke(ins, stale)
        return original(actor, org, operation, **kw)

    monkeypatch.setattr(service, "run", run)
    result = insurer_access.view_by_company(
        service, _actor(ins), "PROFILE",
        lambda tx, units: {"tx": sorted(tx.insurer_units), "units": [str(u["unit_id"]) for u in units]},
    )
    assert result == [{"tx": [ins.pond_a], "units": [ins.pond_a]}]

    # 这家公司全部失效（唯一那口塘在两次事务之间停用）：跳过这家，不抛 404
    calls.clear()

    def run_all(actor, org, operation, **kw):
        calls.append(org)
        if len(calls) == 2:
            with platform() as c:
                c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (ins.pond_a,))
        return original(actor, org, operation, **kw)

    monkeypatch.setattr(service, "run", run_all)
    try:
        assert insurer_access.view_by_company(service, _actor(ins), "PROFILE", lambda tx, units: 1) == []
    finally:
        with platform() as c:
            c.execute("UPDATE farm.production_units SET status='ACTIVE' WHERE unit_id=%s", (ins.pond_a,))


def test_missing_permission_code_is_404_not_403(ins, service):  # noqa: F811
    from huahai_iot_farm import insurer_access
    from huahai_iot_farm.repository import FarmError

    grant(ins, [ins.pond_a], BASIC)
    with pytest.raises(FarmError) as caught:
        insurer_access.view(service, _actor(ins), ins.pond_a, "PROFILE", lambda tx: tx.require("production.read"))
    assert (caught.value.status, caught.value.code) == (404, "RESOURCE_NOT_FOUND")


def test_also_only_adds_codes_of_open_categories(ins, service):  # noqa: F811
    from huahai_iot_farm import insurer_access

    grant(ins, [ins.pond_a], ["PROFILE", "ALERTS"])

    def op(tx):
        return "iot.telemetry.read" in tx.permissions()

    assert insurer_access.view(service, _actor(ins), ins.pond_a, "ALERTS", op, also=("READINGS",)) is False
    grant(ins, [ins.pond_a], ["PROFILE", "READINGS"])
    assert insurer_access.view(service, _actor(ins), ins.pond_a, "ALERTS", op, also=("READINGS",)) is True


def test_widen_covers_same_company_units_with_category(ins, service):  # noqa: F811
    from huahai_iot_farm import insurer_access

    def op(tx):
        return {
            "units": sorted(tx.insurer_units),
            "unit": str(tx.insurer_unit["unit_id"]),
            "visible": sorted(str(u["unit_id"]) for u in tx.insurer_visible),
        }

    grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    grant(ins, [ins.pond_b], ["PROFILE"])
    seen = insurer_access.view(service, _actor(ins), ins.pond_a, "DOCUMENTS", op, widen=True)
    assert seen == {"units": [ins.pond_a], "unit": ins.pond_a, "visible": sorted([ins.pond_a, ins.pond_b])}
    grant(ins, [ins.pond_b], ["PROFILE", "DOCUMENTS"])
    seen = insurer_access.view(service, _actor(ins), ins.pond_a, "DOCUMENTS", op, widen=True)
    assert seen["units"] == sorted([ins.pond_a, ins.pond_b])


def test_widen_drops_stale_peers_but_needs_target(ins, service, monkeypatch):  # noqa: F811
    from huahai_iot_farm import insurer_access
    from huahai_iot_farm.repository import FarmError

    grants = {
        ins.pond_a: grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"]),
        ins.pond_b: grant(ins, [ins.pond_b], ["PROFILE", "DOCUMENTS"]),
    }
    original = service.run

    def revoking(unit):
        calls = []

        def run(actor, org, operation, **kw):
            calls.append(org)
            if len(calls) == 2:  # 第二次事务（替身读取）开始前收回
                revoke(ins, grants[unit])
            return original(actor, org, operation, **kw)

        return run

    def op(tx):
        return sorted(tx.insurer_units)

    # 同公司另一口塘刚被收回：去掉它继续
    monkeypatch.setattr(service, "run", revoking(ins.pond_b))
    assert insurer_access.view(service, _actor(ins), ins.pond_a, "DOCUMENTS", op, widen=True) == [ins.pond_a]
    # 被看的这口塘刚被收回：404
    grants[ins.pond_b] = grant(ins, [ins.pond_b], ["PROFILE", "DOCUMENTS"])
    monkeypatch.setattr(service, "run", revoking(ins.pond_a))
    with pytest.raises(FarmError) as caught:
        insurer_access.view(service, _actor(ins), ins.pond_a, "DOCUMENTS", op, widen=True)
    assert (caught.value.status, caught.value.code) == (404, "RESOURCE_NOT_FOUND")


def test_page_sets_pagination(ins, service):  # noqa: F811
    from huahai_iot_farm import insurer_access

    grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE", "DOCUMENTS"])

    def op(tx):
        rows = tx.page(
            "SELECT unit_id,name FROM farm.production_units WHERE unit_id=ANY(%s::uuid[]) ORDER BY unit_id",
            (list(tx.insurer_units),),
        )
        return {"n": len(rows), "has_more": rows.has_more, "next": rows.next_cursor, "key": tx.alert_cursor_key}

    one = insurer_access.view(
        service, _actor(ins), ins.pond_a, "DOCUMENTS", op, widen=True, page=(b"k" * 32, None, 1, {})
    )
    assert one["n"] == 1 and one["has_more"] is True and one["next"]
    two = insurer_access.view(
        service, _actor(ins), ins.pond_a, "DOCUMENTS", op, widen=True, page=(b"k" * 32, None, 2, {})
    )
    assert two["n"] == 2 and two["has_more"] is False and two["next"] is None
