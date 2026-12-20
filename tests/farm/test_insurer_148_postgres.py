"""保险授权加摄像头照片（SQL 148）：种类 CAMERA、按保险公司的总开关 farm.insurer_camera_access、
admin_rpc.insurer_camera_access_set，以及三个可见单元函数（保险人员 / 平台预览 / 大屏幕账号）补 CAMERA。

规则：授权有效（未收回、在有效期内）且（总开关开通 或 授权勾了 CAMERA）；只对地块（FIELD），塘一律不带。
前提：本地专用测试库（已执行到 next/148）。保险公司、授权、总开关都提交进库
（每个用例新建一家保险公司，互不影响）；改总开关的校验用例在一个事务里做、结束回滚。"""

from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from field_scene import make_field
from insurer_scene import _insurer, as_platform, grant, ins, platform, revoke, scene  # noqa: F401
from people_scene import RUNTIME_DSN
from test_insurer_display_postgres import _display_account
from test_insurers_070_postgres import _act_as, _cmd

SET = "SELECT admin_rpc.insurer_camera_access_set(%s,%s,%s,%s,%s::jsonb)"


def _runtime(sql, params=(), **settings):
    """以 huahai_farm_runtime 身份、设好会话设置后执行一条查询，返回第一列（只读，结束回滚）。"""
    with psycopg.connect(RUNTIME_DSN.read_text().strip()) as c:
        for key, value in settings.items():
            c.execute("SELECT set_config(%s,%s,true)", ("farm." + key, value))
        value = c.execute(sql, params).fetchone()[0]
        c.rollback()
    return value


def _visible(person):
    return _runtime("SELECT farm.insurer_visible_units()", actor_id=str(person))


def _cats(units, unit_id):
    """units 里这个单元的种类；不在 units 里为 None。"""
    found = [u for u in units if str(u["unit_id"]) == str(unit_id)]
    return found[0]["categories"] if found else None


def _switch(ins, enabled, version, reason="试用开通"):  # noqa: F811
    return as_platform(ins, SET, (ins.insurer["insurer_id"], enabled, version, reason, _cmd()))


def test_grant_with_camera_category_shows_camera_on_field(ins):  # noqa: F811
    field = make_field(ins)
    grant(ins, [field, ins.pond_a], ["PROFILE", "CAMERA"])
    units = _visible(ins.person)
    assert _cats(units, field) == ["PROFILE", "CAMERA"]
    assert _cats(units, ins.pond_a) == ["PROFILE"]  # 塘即使授权勾了 CAMERA 也不带


def test_master_switch_adds_camera_to_all_granted_fields(ins):  # noqa: F811
    field = make_field(ins)
    grant(ins, [field, ins.pond_a], ["READINGS"])
    assert "CAMERA" not in _cats(_visible(ins.person), field)
    on = _switch(ins, True, 0)
    assert (on["insurer_id"], on["enabled"], on["version"]) == (ins.insurer["insurer_id"], True, 1)
    units = _visible(ins.person)
    assert _cats(units, field) == ["PROFILE", "READINGS", "CAMERA"]
    assert _cats(units, ins.pond_a) == ["PROFILE", "READINGS"]


def test_master_switch_does_not_reach_ungranted_or_expired(ins):  # noqa: F811
    granted, other = make_field(ins, name="荔枝一区"), make_field(ins, name="荔枝二区")
    _switch(ins, True, 0)
    grant_id = grant(ins, [granted], ["READINGS"])
    units = _visible(ins.person)
    assert "CAMERA" in _cats(units, granted) and _cats(units, other) is None
    revoke(ins, grant_id)
    assert _cats(_visible(ins.person), granted) is None


def test_switch_is_per_insurer(ins):  # noqa: F811
    field = make_field(ins)
    insurer_b, _, person_b, _ = _insurer(ins.s, ins.admin, ins.admin_session, "别家保险")
    grant(ins, [field], ["READINGS"])
    grant(SimpleNamespace(**{**vars(ins), "insurer": insurer_b}), [field], ["READINGS"])
    _switch(ins, True, 0)
    assert "CAMERA" in _cats(_visible(ins.person), field)
    assert _cats(_visible(person_b), field) == ["PROFILE", "READINGS"]


def test_switch_set_versions_reason_and_audit(ins):  # noqa: F811
    insurer = ins.insurer["insurer_id"]
    with platform() as c:
        try:
            # 非平台超管
            plain = c.execute(
                "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                "VALUES(%s,'相机开关普通成员','$argon2id$local-148','ACTIVE') RETURNING user_id",
                ("cam148-" + uuid4().hex[:10],)).fetchone()[0]
            plain_session = c.execute(
                "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,"
                "idle_expires_at,absolute_expires_at,auth_time) "
                "VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
                "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
                (plain, uuid4().hex * 2)).fetchone()[0]
            _act_as(c, plain, plain_session)
            with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"), c.transaction():
                c.execute(SET, (insurer, True, 0, "开", _cmd()))

            _act_as(c, ins.admin, ins.admin_session)
            for reason in ("", "   ", "长" * 201):
                with pytest.raises(psycopg.Error, match="VALIDATION_FAILED"), c.transaction():
                    c.execute(SET, (insurer, True, 0, reason, _cmd()))
            with pytest.raises(psycopg.Error, match="SETTING_UNCHANGED"), c.transaction():
                c.execute(SET, (insurer, False, 0, "关", _cmd()))  # 没有记录 = 没开、版本 0
            command = _cmd()
            on = c.execute(SET, (insurer, True, 0, " 买了摄像头 ", command)).fetchone()[0]
            assert (on["insurer_id"], on["enabled"], on["version"]) == (insurer, True, 1) and on["updated_at"]
            assert c.execute(SET, (insurer, True, 0, " 买了摄像头 ", command)).fetchone()[0] == on  # 幂等
            with pytest.raises(psycopg.Error, match="VERSION_CONFLICT"), c.transaction():
                c.execute(SET, (insurer, False, 0, "关", _cmd()))
            with pytest.raises(psycopg.Error, match="SETTING_UNCHANGED"), c.transaction():
                c.execute(SET, (insurer, True, 1, "再开", _cmd()))
            with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"), c.transaction():
                c.execute(SET, (str(uuid4()), True, 0, "开", _cmd()))

            c.execute("RESET ROLE")
            events = c.execute("SELECT enabled_from, enabled_to, version, reason "
                               "FROM farm.insurer_camera_access_events WHERE insurer_id=%s",
                               (insurer,)).fetchall()
            assert events == [(False, True, 1, "买了摄像头")]
            assert c.execute("SELECT count(*) FROM iot.audit_logs "
                             "WHERE action='insurer.camera_access.update' AND object_id=%s",
                             (insurer,)).fetchone()[0] == 1
            shown = c.execute("SELECT admin_rpc.insurer_json(%s)", (insurer,)).fetchone()[0]
            assert (shown["camera_enabled"], shown["camera_version"]) == (True, 1)
            with pytest.raises(psycopg.Error, match="immutable"), c.transaction():
                c.execute("UPDATE farm.insurer_camera_access_events SET reason='改' WHERE insurer_id=%s",
                          (insurer,))
            c.execute("SET LOCAL ROLE huahai_farm_runtime")
            for table in ("insurer_camera_access", "insurer_camera_access_events"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                    c.execute(f"SELECT 1 FROM farm.{table}")
        finally:
            c.rollback()
    # 没有记录时 insurer_json 是 false / 0
    with platform() as c:
        shown = c.execute("SELECT admin_rpc.insurer_json(%s)", (insurer,)).fetchone()[0]
    assert (shown["camera_enabled"], shown["camera_version"]) == (False, 0)


def test_display_account_and_preview_follow_switch(ins):  # noqa: F811
    field = make_field(ins)
    grant(ins, [field, ins.pond_a], ["READINGS"])
    _, display_admin, _ = _display_account(ins)

    def display():
        return _runtime("SELECT farm.insurer_display_view()", actor_id="", admin_id=display_admin)["units"]

    def preview():
        return _runtime("SELECT farm.insurer_preview(%s)", (ins.insurer["insurer_id"],), actor_id="",
                        platform_super_admin="true", admin_id=str(ins.admin))["units"]

    assert "CAMERA" not in _cats(display(), field) and "CAMERA" not in _cats(preview(), field)
    _switch(ins, True, 0)
    for units in (display(), preview()):
        assert _cats(units, field) == ["PROFILE", "READINGS", "CAMERA"]
        assert _cats(units, ins.pond_a) == ["PROFILE", "READINGS"]
