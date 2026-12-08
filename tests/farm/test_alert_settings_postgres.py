"""预警重做：提醒设置（默认值 / 塘提醒项 / 接收人）。"""

from uuid import uuid4

import psycopg
import pytest
from test_farm_postgres import I, ORG_PATH, ROOT, clients, command, database, unit  # noqa: F401

from huahai_iot_farm import alert_settings
from huahai_iot_farm import models as m
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import PostgresFarmRepository


def owner():
    return psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip(), autocommit=True)


def membership_of(c, user_id):
    return c.execute(
        "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
        (I["organization_id"], user_id),
    ).fetchone()[0]


@pytest.fixture
def configurer(clients):
    """公司管理员默认没有“改提醒设置”，测试里明确授予（与真实授权方式一致）。"""
    with owner() as c:
        membership = membership_of(c, LOCAL_PROFILES["admin"])
        c.execute(
            "DELETE FROM farm.member_permission_overrides WHERE membership_id=%s AND permission_code='iot.alerts.configure'",
            (membership,),
        )
        c.execute(
            """INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by)
            VALUES(%s,%s,'iot.alerts.configure',true,%s)""",
            (I["organization_id"], membership, LOCAL_PROFILES["admin"]),
        )
    yield clients["admin"]


def levels(**kw):
    return {"warn_low": None, "warn_high": None, "crit_low": None, "crit_high": None, **kw}


def item(code=41206, enabled=True, sustain=5, **kw):
    return {"metric_code": code, "enabled": enabled, "sustain_minutes": sustain,
            **levels(**({"warn_low": "4", "crit_low": "3"} | kw))}


def unit_path(unit_id, tail):
    return ORG_PATH + f"/units/{unit_id}/{tail}"


def get_settings(client, unit_id):
    response = client.get(unit_path(unit_id, "alert-items"))
    assert response.status_code == 200, response.text
    return response.json()["data"]


def put_items(client, unit_id, version, items, **kw):
    return client.put(unit_path(unit_id, "alert-items"),
                      json=command(expected_version=version, items=items, **kw))


def put_recipients(client, unit_id, version, user_ids):
    return client.put(unit_path(unit_id, "alert-recipients"),
                      json=command(expected_version=version, user_ids=user_ids))


def new_member(unit_scope=None):
    """新建一个只授权某个塘的在职成员。"""
    user_id = str(uuid4())
    with owner() as c:
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'提醒测试成员')", (user_id,))
        membership = c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status)
            VALUES(%s,%s,'FARMER','SCOPED','ACTIVE') RETURNING membership_id""",
            (I["organization_id"], user_id),
        ).fetchone()[0]
        if unit_scope:
            c.execute(
                "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)",
                (I["organization_id"], membership, unit_scope, LOCAL_PROFILES["admin"]),
            )
    return user_id


def run_service(database, fn):
    return PostgresFarmRepository(database).run(LOCAL_PROFILES["admin"], I["organization_id"], fn)


def test_prefilled_defaults_when_empty(configurer):
    data = get_settings(configurer, unit({"admin": configurer}))
    assert data["version"] == 0
    assert [i["metric_code"] for i in data["items"][:5]] == [41206, 41201, 41202, 41207, 41208]
    assert len(data["items"]) >= 5 and all(i["enabled"] is False and i["configured"] is False for i in data["items"])
    oxygen = data["items"][0]
    assert oxygen["warn_low"] == "4" and oxygen["crit_low"] == "3" and oxygen["sustain_minutes"] == 5
    assert oxygen["name"] and oxygen["probe_state"] in {"OK", "UNBOUND", "NO_DATA"}
    assert data["metric_options"] and {"code", "name", "unit"} <= set(data["metric_options"][0])


def test_save_items_version_conflict_and_replay(configurer):
    u = unit({"admin": configurer})
    body = command(expected_version=0, items=[item(), item(41202, warn_low="6.5", warn_high="9.0", crit_low="6.0",
                                                           crit_high="9.5", sustain=15)])
    first = configurer.put(unit_path(u, "alert-items"), json=body)
    assert first.status_code == 200, first.text
    saved = first.json()["data"]
    assert saved["version"] == 1 and [i["metric_code"] for i in saved["items"] if i["configured"]] == [41206, 41202]
    assert next(i for i in saved["items"] if i["metric_code"] == 41202)["crit_high"] == "9.5"
    replay = configurer.put(unit_path(u, "alert-items"), json=body)
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True
    stale = put_items(configurer, u, 0, [item()])
    assert stale.status_code == 409 and stale.json()["error"]["reason_code"] == "VERSION_CONFLICT"
    # 整塘替换：提交的列表就是全部，没出现的指标被删掉
    second = put_items(configurer, u, 1, [item(enabled=False)])
    assert second.status_code == 200
    data = second.json()["data"]
    assert data["version"] == 2 and [i["metric_code"] for i in data["items"] if i["configured"]] == [41206]
    assert next(i for i in data["items"] if i["metric_code"] == 41206)["enabled"] is False


def test_warn_must_be_wider_than_crit(configurer):
    u = unit({"admin": configurer})
    bad_low = put_items(configurer, u, 0, [item(warn_low="3", crit_low="4")])
    assert bad_low.status_code == 422
    bad_high = put_items(configurer, u, 0, [item(41207, warn_low=None, warn_high="1.0", crit_low=None, crit_high="0.5")])
    assert bad_high.status_code == 422
    none_at_all = put_items(configurer, u, 0, [item(warn_low=None, crit_low=None)])
    assert none_at_all.status_code == 422
    duplicate = put_items(configurer, u, 0, [item(), item()])
    assert duplicate.status_code == 422
    unknown = put_items(configurer, u, 0, [item(99999)])
    assert unknown.status_code == 422 and unknown.json()["error"]["reason_code"] == "UNKNOWN_METRIC"
    assert get_settings(configurer, u)["version"] == 0


def test_recipients_default_to_responsible(configurer, database):
    u = unit({"admin": configurer})
    with owner() as c:
        membership = membership_of(c, LOCAL_PROFILES["farmer"])
        c.execute(
            """INSERT INTO farm.member_responsibilities(organization_id,membership_id,unit_ids,updated_by)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (I["organization_id"], membership, [], LOCAL_PROFILES["admin"]),
        )
        c.execute("UPDATE farm.member_responsibilities SET unit_ids=array_append(unit_ids,%s) WHERE membership_id=%s",
                  (u, membership))
    try:
        data = get_settings(configurer, u)
        assert data["recipients_fallback"] is False
        assert [(r["user_id"], r["source"]) for r in data["recipients"]] == [(LOCAL_PROFILES["farmer"], "RESPONSIBLE")]
        assert set(data["recipients"][0]["channels"]) == {"miniapp_remaining", "oa_bound", "oa_subscribed", "sms"}
        assert data["recipients"][0]["channels"]["miniapp_remaining"] == 0
        resolved = run_service(database, lambda tx: alert_settings.resolve_recipients(tx, u))
        assert [str(x) for x in resolved] == [LOCAL_PROFILES["farmer"]]
        # 手动再加一个人：并集；负责人本人重复提交不会变成手动
        extra = new_member(u)
        saved = put_recipients(configurer, u, data["recipients_version"], [LOCAL_PROFILES["farmer"], extra])
        assert saved.status_code == 200, saved.text
        got = {r["user_id"]: r["source"] for r in saved.json()["data"]["recipients"]}
        assert got == {LOCAL_PROFILES["farmer"]: "RESPONSIBLE", extra: "MANUAL"}
        resolved = run_service(database, lambda tx: alert_settings.resolve_recipients(tx, u))
        assert {str(x) for x in resolved} == set(got)
    finally:
        with owner() as c:
            c.execute("UPDATE farm.member_responsibilities SET unit_ids=array_remove(unit_ids,%s) WHERE membership_id=%s",
                      (u, membership))


def test_recipients_fallback_to_managers(configurer, database):
    u = unit({"admin": configurer})
    data = get_settings(configurer, u)
    assert data["recipients_fallback"] is True and data["recipients"]
    assert {r["source"] for r in data["recipients"]} == {"MANAGER"}
    assert LOCAL_PROFILES["admin"] in {r["user_id"] for r in data["recipients"]}
    managers = run_service(database, lambda tx: alert_settings._managers(tx))
    resolved = run_service(database, lambda tx: alert_settings.resolve_recipients(tx, u))
    assert set(resolved) <= set(managers) and LOCAL_PROFILES["admin"] in {str(x) for x in resolved}


def test_recipient_without_access_rejected(configurer):
    u = unit({"admin": configurer})
    outsider = new_member(I["unit_a_id"])  # 只被授权了别的塘
    data = get_settings(configurer, u)
    denied = put_recipients(configurer, u, data["recipients_version"], [outsider])
    assert denied.status_code == 422 and denied.json()["error"]["reason_code"] == "RECIPIENT_NO_ACCESS"
    insider = new_member(u)
    ok = put_recipients(configurer, u, data["recipients_version"], [insider])
    assert ok.status_code == 200 and [r["source"] for r in ok.json()["data"]["recipients"]] == ["MANUAL"]
    stale = put_recipients(configurer, u, data["recipients_version"], [])
    assert stale.status_code == 409
    cleared = put_recipients(configurer, u, ok.json()["data"]["recipients_version"], [])
    assert cleared.status_code == 200 and cleared.json()["data"]["recipients_fallback"] is True


def test_probe_unbound_reported(configurer, monkeypatch):
    u = unit({"admin": configurer})

    def reading(resolution, quality="GOOD"):
        return {"unit_id": u, "metric_code": 41206, "value_text": "5.2", "observed_at": "2026-11-18T08:00:00+00:00",
                "quality": quality, "collection_provenance": {"resolution_state": resolution}}

    cases = {
        "none": ([], "NO_DATA"),
        "unbound": ([reading("UNRESOLVED")], "UNBOUND"),
        "ok": ([reading("RESOLVED")], "OK"),
        "bad_quality": ([reading("RESOLVED", quality="BAD")], "NO_DATA"),
    }
    for name, (readings, expected) in cases.items():
        monkeypatch.setattr(alert_settings, "_latest_readings",
                            lambda tx, unit_ids, codes, r=readings: {(str(u), 41206): r} if r else {})
        oxygen = get_settings(configurer, u)["items"][0]
        assert oxygen["probe_state"] == expected, name
        if name == "none":
            assert oxygen["last_value"] is None and oxygen["last_observed_at"] is None
        else:
            assert oxygen["last_value"] == "5.2" and oxygen["last_observed_at"]


def test_real_readings_query_runs(configurer, database):
    """不经替身：读数函数在真实库里能执行（读不到数据时是 NO_DATA，而不是悄悄出错）。"""
    u = unit({"admin": configurer})

    def probe(tx):
        facts = tx.one("SELECT farm.overview_iot(%s::uuid[], '{}'::uuid[], %s::int[]) AS facts", ([u], [41206]))["facts"]
        return facts["readings"], alert_settings._latest_readings(tx, [u], [41206])

    readings, grouped = run_service(database, probe)
    assert isinstance(readings, list) and grouped == {}
    assert get_settings(configurer, u)["items"][0]["probe_state"] == "NO_DATA"


def test_read_only_member_cannot_save(clients, configurer):
    u = unit({"admin": configurer})
    farmer = clients["farmer"]
    assert farmer.get(unit_path(u, "alert-items")).status_code == 200  # 能看
    denied = put_items(farmer, u, 0, [item()])
    assert denied.status_code == 403
    assert put_recipients(farmer, u, 0, []).status_code == 403
    assert farmer.put(ORG_PATH + "/alert-defaults", json=command(expected_version=1, items=[item()])).status_code == 403
    assert get_settings(configurer, u)["version"] == 0


def test_defaults_version_and_overview(configurer):
    before = configurer.get(ORG_PATH + "/alert-defaults").json()["data"]
    assert [i["metric_code"] for i in before["items"][:5]] == [41206, 41201, 41202, 41207, 41208]
    original = next(i for i in before["items"] if i["metric_code"] == 41206)
    changed = {**item(), "warn_low": "4.5", "crit_low": "3", "sustain_minutes": 6}
    body = command(expected_version=before["version"], items=[changed])
    try:
        saved = configurer.put(ORG_PATH + "/alert-defaults", json=body)
        assert saved.status_code == 200, saved.text
        data = saved.json()["data"]
        assert data["version"] == before["version"] + 1
        assert next(i for i in data["items"] if i["metric_code"] == 41206)["warn_low"] == "4.5"
        assert len(data["items"]) == len(before["items"])  # 其余默认值不动
        stale = configurer.put(ORG_PATH + "/alert-defaults", json=command(expected_version=before["version"], items=[changed]))
        assert stale.status_code == 409
    finally:
        current = configurer.get(ORG_PATH + "/alert-defaults").json()["data"]
        configurer.put(ORG_PATH + "/alert-defaults", json=command(
            expected_version=current["version"],
            items=[{**item(), "warn_low": original["warn_low"], "crit_low": original["crit_low"],
                    "sustain_minutes": original["sustain_minutes"]}]))
    u = unit({"admin": configurer})
    assert put_items(configurer, u, 0, [item()]).status_code == 200
    listing = configurer.get(ORG_PATH + "/alert-settings").json()["data"]["units"]
    row = next(x for x in listing if x["unit_id"] == u)
    assert row["enabled_count"] == 1 and row["recipient_count"] >= 1 and row["name"]
    assert {"code", "station_name", "problems"} <= set(row)
    assert any("探头" in p or "数据" in p for p in row["problems"])  # 没有读数，要提示


def test_models_validate_lines():
    with pytest.raises(ValueError):
        m.AlertItemIn(metric_code=41206, enabled=True, sustain_minutes=5, warn_low="3", crit_low="4")
    with pytest.raises(ValueError):
        m.AlertItemIn(metric_code=41206, enabled=True, sustain_minutes=241, warn_low="4")
    with pytest.raises(ValueError):
        m.AlertRecipientsSave(client_command_id=uuid4(), expected_version=0, user_ids=[uuid4()] * 2)
    with pytest.raises(ValueError):
        m.AlertRecipientsSave(client_command_id=uuid4(), expected_version=0, user_ids=[uuid4() for _ in range(21)])


def grant_configure(user_id):
    with owner() as c:
        membership = membership_of(c, user_id)
        c.execute(
            """INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by)
            VALUES(%s,%s,'iot.alerts.configure',true,%s)""",
            (I["organization_id"], membership, LOCAL_PROFILES["admin"]),
        )


def test_configure_override_member_scoped_elsewhere_is_rejected(configurer):
    u = unit({"admin": configurer})
    other = new_member(I["unit_a_id"])
    grant_configure(other)
    version = get_settings(configurer, u)["recipients_version"]
    denied = put_recipients(configurer, u, version, [other])
    assert denied.status_code == 422 and denied.json()["error"]["reason_code"] == "RECIPIENT_NO_ACCESS"


def test_resolve_drops_revoked_and_scoped_out_managers(configurer, database):
    u = unit({"admin": configurer})
    member = new_member(u)
    version = get_settings(configurer, u)["recipients_version"]
    assert put_recipients(configurer, u, version, [member]).status_code == 200
    assert member in {str(x) for x in run_service(database, lambda tx: alert_settings.resolve_recipients(tx, u))}
    with owner() as c:  # 撤销该成员对这口塘的范围
        c.execute("DELETE FROM farm.member_scopes WHERE membership_id=%s", (membership_of(c, member),))
    resolved = {str(x) for x in run_service(database, lambda tx: alert_settings.resolve_recipients(tx, u))}
    assert member not in resolved
    # 兜底：配置权成员但范围在别处，不在兜底名单里
    manager = new_member(I["unit_a_id"])
    grant_configure(manager)
    resolved = {str(x) for x in run_service(database, lambda tx: alert_settings.resolve_recipients(tx, u))}
    assert manager not in resolved
    shown = {r["user_id"] for r in get_settings(configurer, u)["recipients"]}
    assert manager not in shown


def test_crit_needs_matching_warn_line():
    with pytest.raises(ValueError):
        m.AlertItemIn(metric_code=41206, enabled=True, sustain_minutes=5, warn_low="4", crit_high="3")
    d = m.AlertDefaultsSave(client_command_id=uuid4(), expected_version=0,
                            items=[{"metric_code": 41206, "sustain_minutes": 5, "warn_low": "4"}])
    assert d.items[0].enabled is True


def test_new_company_defaults_seeded_on_first_read(configurer):
    """新公司（或默认值被清空的公司）第一次读默认值 / 塘提醒设置时懒补 5 条默认值，不需要迁移再跑一遍。"""
    with owner() as c:
        c.execute("DELETE FROM farm.alert_defaults WHERE organization_id=%s", (I["organization_id"],))
    response = configurer.get(ORG_PATH + "/alert-defaults")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert [i["metric_code"] for i in data["items"]] == [41206, 41201, 41202, 41207, 41208]
    assert data["version"] == 1
    with owner() as c:
        c.execute("DELETE FROM farm.alert_defaults WHERE organization_id=%s", (I["organization_id"],))
    settings = get_settings(configurer, unit({"admin": configurer}))  # 塘提醒设置页同样会补
    assert [i["metric_code"] for i in settings["items"][:5]] == [41206, 41201, 41202, 41207, 41208]
    with owner() as c:
        assert c.execute(
            "SELECT count(*) FROM farm.alert_defaults WHERE organization_id=%s", (I["organization_id"],)
        ).fetchone()[0] == 5


def test_recipient_access_is_batched_and_requires_active_owner(configurer, database):
    """接收人权限判定批量查询：塘数、人数增加时查询次数不变；最高负责人账号停用后不再算能收。"""
    from psycopg.rows import dict_row

    from huahai_iot_farm.repository import Tx

    units = [unit({"admin": configurer}) for _ in range(3)]
    members = [new_member(u) for u in units]
    admin = LOCAL_PROFILES["admin"]

    def counted(wanted_units):
        def fn(tx):
            calls = {"n": 0}
            for name in ("one", "all"):
                original = getattr(tx, name)

                def wrapper(*args, _original=original, **kw):
                    calls["n"] += 1
                    return _original(*args, **kw)

                setattr(tx, name, wrapper)
            rows = {
                str(r["unit_id"]): r
                for r in tx.all(
                    "SELECT unit_id,station_id,group_id FROM farm.production_units WHERE unit_id=ANY(%s::uuid[])",
                    (wanted_units,),
                )
            }
            calls["n"] = 0
            result = alert_settings._access_map(tx, {u: (rows[u], [*members, admin]) for u in wanted_units})
            return calls["n"], {k: sorted(v) for k, v in result.items()}

        return run_service(database, fn)

    one, small = counted(units[:1])
    three, big = counted(units)
    assert one == three  # 不随塘数增长
    for u, member in zip(units, members, strict=True):
        assert set(big[u]) == {member, admin}  # 每人只对自己被授权的塘有效；负责人对全部塘有效
    # 负责人账号停用：同一事务里核对后回滚，不影响共享库
    with psycopg.connect((ROOT / ".local/farm-dev/owner-dsn").read_text().strip()) as c:
        c.row_factory = dict_row
        c.execute("UPDATE farm.business_users SET status='DISABLED' WHERE user_id=%s", (admin,))
        tx = Tx(c, admin, I["organization_id"])
        row = c.execute(
            "SELECT unit_id,station_id,group_id FROM farm.production_units WHERE unit_id=%s", (units[0],)
        ).fetchone()
        assert admin not in alert_settings._access_set(tx, row, [admin, members[0]])
        c.rollback()


class PlaceTx:
    """只够走到版本冲突 / 无权限提示的假事务：单元类型由参数给定。"""

    org = "org"

    def __init__(self, unit_type):
        self.unit_type = unit_type

    def require(self, code):
        pass

    def resource(self, kind, unit_id):
        return {"unit_id": unit_id}

    def one(self, sql, params):
        return {"unit_type": self.unit_type} if "unit_type" in sql else {"v": 5}

    def all(self, sql, params):
        return []

    def execute(self, sql, params=None):
        pass

    def command(self, key, body, apply):
        return apply()


@pytest.mark.parametrize("unit_type,place", [("FIELD", "这块地"), ("POND", "这口塘")])
def test_conflict_and_access_messages_name_field_or_pond(monkeypatch, unit_type, place):
    from types import SimpleNamespace

    from huahai_iot_farm.repository import FarmError

    soil = next(iter(alert_settings._field_metric_lookup()))
    monkeypatch.setattr(alert_settings, "_company_metric_lookup", lambda tx: {soil: {}})
    tx = PlaceTx(unit_type)
    items = SimpleNamespace(expected_version=0, items=[SimpleNamespace(metric_code=soil)])
    with pytest.raises(FarmError) as stale:
        alert_settings.save_unit_items(tx, "u1", items)
    assert stale.value.message == f"{place}的提醒设置刚被别人改过，已为你刷新"
    with pytest.raises(FarmError) as stale_people:
        alert_settings.save_unit_recipients(tx, "u1", SimpleNamespace(expected_version=0, user_ids=[]))
    assert stale_people.value.message == f"{place}的接收人刚被别人改过，已为你刷新"
    monkeypatch.setattr(alert_settings, "_recipient_sets", lambda tx, ids: {"u1": {"responsible": []}})
    monkeypatch.setattr(alert_settings, "_access_set", lambda tx, unit, ids: set())
    body = SimpleNamespace(expected_version=alert_settings._manual_version(tx, "u1"), user_ids=[uuid4()])
    with pytest.raises(FarmError) as denied:
        alert_settings.save_unit_recipients(tx, "u1", body)
    assert denied.value.message == f"只能选择有{place}查看权限的在职成员"
    if unit_type == "FIELD":
        assert "塘" not in stale.value.message + stale_people.value.message + denied.value.message
