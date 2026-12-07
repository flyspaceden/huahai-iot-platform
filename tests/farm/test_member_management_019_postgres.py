"""SQL 019（第四期 Task 1）：申请选基地、按手机号添加、解除微信、号码让给新的人、换号同步。
只测主流程与安全；只连本机任务专用测试库（.local/farm-dev/owner-dsn），每个用例在一个事务里造数、
切到 huahai_farm_runtime 按正常 RLS 调用，结束回滚。"""

import hashlib
import re
import secrets
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/019_member_management.sql"
DOWN = ROOT / "sql/baseline/next/rollback/019_member_management_down.sql"

pytestmark = pytest.mark.skipif(not DSN_FILE.exists(), reason="未起本机专用测试库")

strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


@contextmanager
def tx():
    dsn = DSN_FILE.read_text().strip()
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    assert parsed["host"] == "127.0.0.1" and parsed["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        try:
            yield c
        finally:
            c.rollback()


def new_phone():
    return "+86139" + "".join(secrets.choice("0123456789") for _ in range(8))


def phone_hash(phone):
    return hashlib.sha256((phone + "test-only").encode()).hexdigest()


def owner(c):
    c.execute("RESET ROLE")


def as_runtime(c, actor, org=None):
    owner(c)
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute(
        "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true),"
        "set_config('farm.platform_super_admin','false',true)",
        (str(actor), str(org) if org else ""),
    )


def one(c, sql, params=()):
    return c.execute(sql, params).fetchone()


def company(c, *, public=True):
    """一家公司 + 东平 / 西平两个基地（各一个塘组、一口塘）。"""
    owner(c)
    org = uuid4()
    c.execute(
        "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)", (org, "第四期" + org.hex[:6])
    )
    c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    ids = {"org": org}
    for key, name in (("east", "东平基地"), ("west", "西平基地")):
        station = uuid4()
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,%s,'AQUACULTURE')",
            (station, org, "P4-" + station.hex[:12], name),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        ids[key] = station
    c.execute(
        "INSERT INTO farm.company_directory_settings(organization_id,public_join_enabled) VALUES(%s,%s)",
        (org, public),
    )
    return ids


def person(c, *, phone=None, verified=False, wechat=False, name="测试人员"):
    owner(c)
    user = uuid4()
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,phone,phone_verified_at) VALUES(%s,%s,%s,%s)",
        (user, name, phone, "now()" if verified else None),
    )
    if verified:
        c.execute("UPDATE farm.business_users SET phone_verified_at=now() WHERE user_id=%s", (user,))
    if wechat:
        c.execute(
            "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-p4-test',%s)",
            (user, "openid-" + user.hex),
        )
    return user


def join(c, org, user, role="FARMER", status="ACTIVE", scope="SCOPED"):
    owner(c)
    return one(
        c,
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
        "VALUES(%s,%s,%s,%s,%s) RETURNING membership_id",
        (org, user, role, scope, status),
    )["membership_id"]


def session(c, user):
    owner(c)
    return one(
        c,
        "INSERT INTO farm.app_sessions(user_id,scope_kind,token_hash,family_id,expires_at) "
        "VALUES(%s,'IDENTITY',%s,%s,now()+interval '1 hour') RETURNING session_id",
        (user, secrets.token_hex(32), uuid4()),
    )["session_id"]


def proved(c, user, phone):
    """本人刚用过（已消费）这个号码的短信验证码（与 phone_binding.bind 写的一致）。"""
    owner(c)
    c.execute(
        "INSERT INTO farm.phone_bind_challenges(challenge_id,user_id,phone,code_hash,delivered,expires_at,"
        "consumed_at) VALUES(%s,%s,%s,'x',true,now()+interval '5 minutes',now())",
        (secrets.token_urlsafe(32), user, phone),
    )


def reason(error):
    return str(error).split("HUAI_REASON:", 1)[-1].split(":", 1)[0].splitlines()[0].strip()


def manager_of(c, ids):
    boss = person(c, phone=new_phone(), verified=True, wechat=True, name="东平场长")
    member = join(c, ids["org"], boss, "MANAGER")
    owner(c)
    c.execute(
        "INSERT INTO farm.member_scopes(organization_id,membership_id,station_id,granted_by) "
        "VALUES(%s,%s,%s,%s)",
        (ids["org"], member, ids["east"], boss),
    )
    return boss


def super_of(c, ids):
    """本公司超级管理员（微信侧任命）。"""
    boss = person(c, phone=new_phone(), verified=True, wechat=True, name="公司超管")
    member = join(c, ids["org"], boss, "COMPANY_ADMIN", scope="ALL_COMPANY")
    owner(c)
    c.execute(
        "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
        "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
        (ids["org"], boss, member, boss),
    )
    return boss


def add(c, actor, org, phone, role="FARMER", if_stopped=None, name="示例成员甲"):
    as_runtime(c, actor, org)
    return one(
        c, "SELECT farm.add_member_by_phone(%s,%s,%s,'SCOPED',%s) AS v", (name, phone, role, if_stopped)
    )["v"]


def test_join_request_station_and_public_stations():
    with tx() as c:
        ids = company(c)
        other = company(c)
        closed = company(c, public=False)
        applicant = person(c, phone=new_phone(), verified=True, wechat=True)
        as_runtime(c, applicant)
        rows = c.execute("SELECT * FROM farm.public_join_stations(%s)", (ids["org"],)).fetchall()
        assert [r["name"] for r in rows] == ["东平基地", "西平基地"]
        assert c.execute("SELECT * FROM farm.public_join_stations(%s)", (closed["org"],)).fetchall() == []
        request = one(
            c,
            "INSERT INTO farm.company_join_requests(organization_id,user_id,applicant_name,station_id) "
            "VALUES(%s,%s,'申请人',%s) RETURNING request_id",
            (ids["org"], applicant, ids["east"]),
        )["request_id"]
        assert one(c, "SELECT farm.join_request_station_name(%s) AS n", (request,))["n"] == "东平基地"
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            c.execute(
                "INSERT INTO farm.company_join_requests(organization_id,user_id,applicant_name,station_id) "
                "VALUES(%s,%s,'申请人',%s)",
                (other["org"], applicant, ids["east"]),  # 别家公司的基地
            )
        c.execute("ROLLBACK TO SAVEPOINT s")


def test_phone_check_needs_manager_and_add_member_four_outcomes():
    with tx() as c:
        ids = company(c)
        elsewhere = company(c)
        boss = manager_of(c, ids)
        farmer = person(c, phone=new_phone(), verified=True, wechat=True)
        join(c, ids["org"], farmer)

        # 普通养殖员会话不能探号
        as_runtime(c, farmer, ids["org"])
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as denied:
            c.execute("SELECT farm.member_phone_check(%s)", (new_phone(),))
        assert reason(denied.value) == "SCOPE_FORBIDDEN"
        c.execute("ROLLBACK TO SAVEPOINT s")

        # NEW：建人（未验证、无微信）+ 成员关系
        phone = new_phone()
        as_runtime(c, boss, ids["org"])
        assert one(c, "SELECT farm.member_phone_check(%s) AS v", (phone,))["v"]["outcome"] == "NEW"
        created = add(c, boss, ids["org"], phone)
        assert created["outcome"] == "CREATED"
        owner(c)
        row = one(c, "SELECT * FROM farm.business_users WHERE user_id=%s", (created["user_id"],))
        assert row["phone"] == phone and row["phone_verified_at"] is None and row["display_name"] == "示例成员甲"
        assert (
            one(
                c,
                "SELECT status FROM farm.company_memberships WHERE membership_id=%s",
                (created["membership_id"],),
            )["status"]
            == "ACTIVE"
        )

        # SAME_PERSON：别家公司在用 → 同一个人加入本公司
        other_phone = new_phone()
        someone = person(c, phone=other_phone, verified=True, wechat=True, name="别家的人")
        join(c, elsewhere["org"], someone)
        as_runtime(c, boss, ids["org"])
        assert (
            one(c, "SELECT farm.member_phone_check(%s) AS v", (other_phone,))["v"]["outcome"] == "SAME_PERSON"
        )
        same = add(c, boss, ids["org"], other_phone)
        assert same["outcome"] == "ADDED_EXISTING" and same["user_id"] == str(someone)

        # ACTIVE_HERE：再加一次被拒，判定带姓名
        check = one(c, "SELECT farm.member_phone_check(%s) AS v", (other_phone,))["v"]
        assert check["outcome"] == "ACTIVE_HERE" and check["display_name"] == "别家的人"
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as here:
            add(c, boss, ids["org"], other_phone)
        assert reason(here.value) == "PHONE_ACTIVE_HERE"
        c.execute("ROLLBACK TO SAVEPOINT s")

        # 本公司停用 + RESTORE → 同一成员关系恢复，用本次职责；别家仍在用 → 不能“是另一个人”
        owner(c)
        c.execute(
            "UPDATE farm.company_memberships SET status='SUSPENDED' WHERE membership_id=%s",
            (same["membership_id"],),
        )
        as_runtime(c, boss, ids["org"])
        check = one(c, "SELECT farm.member_phone_check(%s) AS v", (other_phone,))["v"]
        assert (check["outcome"], check["stopped_here"], check["can_be_new_person"]) == (
            "STOPPED",
            True,
            False,
        )
        for choice, code in (
            (None, "PHONE_STOPPED_CHOICE_REQUIRED"),
            ("NEW_PERSON", "NEW_PERSON_NOT_ALLOWED"),
        ):
            c.execute("SAVEPOINT s")
            with pytest.raises(psycopg.errors.RaiseException) as refused:
                add(c, boss, ids["org"], other_phone, if_stopped=choice)
            assert reason(refused.value) == code
            c.execute("ROLLBACK TO SAVEPOINT s")
        restored = add(c, boss, ids["org"], other_phone, role="OBSERVER", if_stopped="RESTORE")
        assert restored == {
            "membership_id": same["membership_id"],
            "user_id": str(someone),
            "outcome": "RESTORED",
        }
        owner(c)
        assert one(
            c,
            "SELECT status,role_code FROM farm.company_memberships WHERE membership_id=%s",
            (same["membership_id"],),
        ) == {"status": "ACTIVE", "role_code": "OBSERVER"}

        # 不能直接加公司超级管理员
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as reserved:
            add(c, boss, ids["org"], new_phone(), role="COMPANY_ADMIN")
        assert reason(reserved.value) == "SUPER_ADMIN_ROLE_RESERVED"
        c.execute("ROLLBACK TO SAVEPOINT s")


def test_new_person_takes_number_from_fully_stopped_person_history_kept():
    with tx() as c:
        ids = company(c)
        other = company(c)
        boss = manager_of(c, ids)
        phone = new_phone()
        old = person(c, phone=phone, verified=True, wechat=True, name="离职老王")
        old_member = join(c, other["org"], old, status="LEFT")
        old_session = session(c, old)
        # 旧人有电脑短信账号（成员影子账号）
        owner(c)
        admin_id = one(
            c,
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'离职老王','$argon2id$test','ACTIVE') RETURNING user_id",
            ("sms_" + phone_hash(phone),),
        )["user_id"]
        c.execute(
            "INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(%s,%s,false)",
            (phone_hash(phone), admin_id),
        )
        c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin_id, old))

        as_runtime(c, boss, ids["org"])
        check = one(c, "SELECT farm.member_phone_check(%s) AS v", (phone,))["v"]
        assert (check["outcome"], check["stopped_here"], check["can_be_new_person"]) == (
            "STOPPED",
            False,
            True,
        )
        # 用户决定 6：旧主人从没在本公司待过 → 场长不能选“是另一个人”，公司超管可以
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as manager_refused:
            add(c, boss, ids["org"], phone, if_stopped="NEW_PERSON", name="新来的小李")
        assert reason(manager_refused.value) == "NEW_PERSON_SUPER_ADMIN_ONLY"
        c.execute("ROLLBACK TO SAVEPOINT s")
        result = add(c, super_of(c, ids), ids["org"], phone, if_stopped="NEW_PERSON", name="新来的小李")
        assert result["outcome"] == "NEW_PERSON" and result["user_id"] != str(old)

        owner(c)
        old_row = one(c, "SELECT * FROM farm.business_users WHERE user_id=%s", (old,))
        assert (
            old_row["phone"] is None
            and old_row["phone_verified_at"] is None
            and old_row["status"] == "ACTIVE"
        )
        assert one(c, "SELECT count(*) AS n FROM farm.wechat_identities WHERE user_id=%s", (old,))["n"] == 0
        assert one(c, "SELECT revoked_at FROM farm.app_sessions WHERE session_id=%s", (old_session,))[
            "revoked_at"
        ]
        assert one(
            c, "SELECT membership_id FROM farm.company_memberships WHERE membership_id=%s", (old_member,)
        )
        # 电脑上旧号也登录不了：手机号身份删掉、短信登录名不再是 sms_<摘要>
        assert (
            one(c, "SELECT count(*) AS n FROM iam.phone_identities WHERE user_id=%s", (admin_id,))["n"] == 0
        )
        assert not one(c, "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (admin_id,))[
            "login_name"
        ].startswith("sms_")
        new_row = one(c, "SELECT * FROM farm.business_users WHERE user_id=%s", (result["user_id"],))
        assert new_row["phone"] == phone and new_row["display_name"] == "新来的小李"
        event = one(c, "SELECT * FROM farm.person_claim_events WHERE from_user_id=%s", (old,))
        assert event["outcome"] == "RETIRE" and str(event["to_user_id"]) == result["user_id"]


def test_unbind_wechat_then_same_phone_claims_back_original_person():
    with tx() as c:
        ids = company(c)
        boss = manager_of(c, ids)
        phone = new_phone()
        farmer = person(c, phone=phone, verified=True, wechat=True, name="东平养殖员")
        member = join(c, ids["org"], farmer)
        farmer_session = session(c, farmer)

        # 不能对自己；普通养殖员不能解别人
        as_runtime(c, boss, ids["org"])
        boss_member = one(c, "SELECT membership_id FROM farm.company_memberships WHERE user_id=%s", (boss,))[
            "membership_id"
        ]
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as self_unbind:
            c.execute("SELECT farm.unbind_member_wechat(%s)", (boss_member,))
        assert reason(self_unbind.value) == "CANNOT_CHANGE_SELF"
        c.execute("ROLLBACK TO SAVEPOINT s")

        as_runtime(c, boss, ids["org"])
        done = one(c, "SELECT farm.unbind_member_wechat(%s) AS v", (member,))["v"]
        assert done == {"user_id": str(farmer), "removed": 1}
        assert one(c, "SELECT farm.unbind_member_wechat(%s) AS v", (member,))["v"]["removed"] == 0  # 幂等
        flags = {
            r["user_id"]: r["wechat_bound"]
            for r in c.execute("SELECT * FROM farm.company_member_identity_flags()").fetchall()
        }
        assert flags[farmer] is False and flags[boss] is True
        owner(c)
        assert one(c, "SELECT revoked_at FROM farm.app_sessions WHERE session_id=%s", (farmer_session,))[
            "revoked_at"
        ]
        assert one(c, "SELECT phone FROM farm.business_users WHERE user_id=%s", (farmer,))["phone"] == phone

        # 同一手机号用新微信（空白记录）重新验证 → CLAIM 回到原来的人，不新建人
        blank = person(c, wechat=True, name="新用户")
        proved(c, blank, phone)
        as_runtime(c, blank)
        assert one(c, "SELECT farm.phone_claim_outcome(%s) AS v", (phone,))["v"] == "CLAIM"
        assert one(c, "SELECT farm.claim_person_by_phone(%s) AS v", (phone,))["v"] == farmer


def test_unbind_refused_when_person_still_active_in_another_company():
    """用户决定 5：这个人还在别的公司在用 → 本公司场长 / 超管都不能解绑，只有平台超管能。"""
    with tx() as c:
        ids, other = company(c), company(c)
        boss = manager_of(c, ids)
        shared = person(c, phone=new_phone(), verified=True, wechat=True, name="两家都在")
        member = join(c, ids["org"], shared)
        join(c, other["org"], shared)
        as_runtime(c, boss, ids["org"])
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as refused:
            c.execute("SELECT farm.unbind_member_wechat(%s)", (member,))
        assert reason(refused.value) == "PERSON_ACTIVE_ELSEWHERE"
        c.execute("ROLLBACK TO SAVEPOINT s")

        # 平台超管（关联电脑账号在任 PLATFORM_SUPER_ADMIN）进入公司 → 可以解绑
        owner(c)
        c.execute("INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员') "
                  "ON CONFLICT (role_code) DO NOTHING")
        admin_id = one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                          "VALUES(%s,'平台','$argon2id$test','ACTIVE') RETURNING user_id",
                       ("platform-" + uuid4().hex[:12],))["user_id"]
        c.execute("INSERT INTO iam.user_roles(user_id,role_id,valid_from) "
                  "SELECT %s,role_id,now()-interval '1 minute' FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'",
                  (admin_id,))
        platform = person(c, name="平台")
        c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin_id, platform))
        as_runtime(c, platform, ids["org"])
        assert one(c, "SELECT farm.unbind_member_wechat(%s) AS v", (member,))["v"]["removed"] == 1


def test_retire_when_previous_owner_fully_stopped():
    with tx() as c:
        ids = company(c)
        phone = new_phone()
        old = person(c, phone=phone, verified=True, wechat=True, name="原机主")
        old_member = join(c, ids["org"], old, status="SUSPENDED")
        blank = person(c, wechat=True, name="新用户")
        proved(c, blank, phone)
        as_runtime(c, blank)
        assert one(c, "SELECT farm.phone_claim_outcome(%s) AS v", (phone,))["v"] == "RETIRE"
        assert one(c, "SELECT farm.phone_in_use_by_other(%s) AS v", (phone,))["v"] is False
        assert one(c, "SELECT farm.claim_person_by_phone(%s) AS v", (phone,))["v"] == blank
        owner(c)
        assert one(c, "SELECT phone FROM farm.business_users WHERE user_id=%s", (old,))["phone"] is None
        assert one(c, "SELECT count(*) AS n FROM farm.wechat_identities WHERE user_id=%s", (old,))["n"] == 0
        assert (
            one(
                c, "SELECT count(*) AS n FROM farm.company_memberships WHERE membership_id=%s", (old_member,)
            )["n"]
            == 1
        )

        # 还在别家公司在用 / 仍是在任超管 → 不是 RETIRE（有历史又绑着微信 → CONFLICT）
        phone2 = new_phone()
        busy = person(c, phone=phone2, verified=True, wechat=True)
        join(c, ids["org"], busy, status="LEFT")
        join(c, company(c)["org"], busy)
        another = person(c, wechat=True)
        proved(c, another, phone2)
        as_runtime(c, another)
        assert one(c, "SELECT farm.phone_claim_outcome(%s) AS v", (phone2,))["v"] == "REBIND"


def shadow(c, user, phone, *, mfa=False):
    owner(c)
    admin_id = one(
        c,
        "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status,mfa_status) "
        "VALUES(%s,'换号人员','$argon2id$test','ACTIVE',%s) RETURNING user_id",
        ("sms_" + phone_hash(phone), "ENROLLED" if mfa else "NOT_ENROLLED"),
    )["user_id"]
    c.execute(
        "INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(%s,%s,false)",
        (phone_hash(phone), admin_id),
    )
    c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin_id, user))
    return admin_id


def test_change_own_phone_syncs_computer_login():
    with tx() as c:
        ids = company(c)
        old_phone, phone = new_phone(), new_phone()
        me = person(c, phone=old_phone, verified=True, wechat=True)
        join(c, ids["org"], me)
        admin_id = shadow(c, me, old_phone)
        proved(c, me, phone)
        as_runtime(c, me)
        assert one(c, "SELECT farm.change_own_phone(%s,%s) AS v", (phone, phone_hash(phone)))["v"] == {
            "outcome": "NEW"
        }
        owner(c)
        assert one(c, "SELECT phone FROM farm.business_users WHERE user_id=%s", (me,))["phone"] == phone
        assert one(c, "SELECT phone_hash FROM iam.phone_identities WHERE user_id=%s", (admin_id,))[
            "phone_hash"
        ] == phone_hash(phone)
        assert one(c, "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (admin_id,))[
            "login_name"
        ] == "sms_" + phone_hash(phone)
        assert (
            one(
                c,
                "SELECT count(*) AS n FROM iam.phone_identities WHERE phone_hash=%s",
                (phone_hash(old_phone),),
            )["n"]
            == 0
        )

        # 新号属于另一位有历史的在用成员 → 拒绝；没有短信证明 → 拒绝
        taken = new_phone()
        busy = person(c, phone=taken, verified=True, wechat=True)
        join(c, ids["org"], busy)
        proved(c, me, taken)
        as_runtime(c, me)
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as conflict:
            c.execute("SELECT farm.change_own_phone(%s,%s)", (taken, phone_hash(taken)))
        assert reason(conflict.value) == "PHONE_BELONGS_TO_OTHER"
        c.execute("ROLLBACK TO SAVEPOINT s")
        unproved = new_phone()
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as proof:
            c.execute("SELECT farm.change_own_phone(%s,%s)", (unproved, phone_hash(unproved)))
        assert reason(proof.value) == "PHONE_PROOF_REQUIRED"
        c.execute("ROLLBACK TO SAVEPOINT s")


def admin_session(c, admin_user):
    owner(c)
    token = hashlib.sha256(str(uuid4()).encode()).hexdigest()
    sid = uuid4()
    c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
        "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
        "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
        "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
        (sid, uuid4(), token, "f" * 64, admin_user),
    )
    c.execute(
        "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
        "VALUES(%s,%s,%s,now())",
        (token, sid, "f" * 64),
    )
    return token, sid


def test_restored_person_with_new_phone_logs_in_on_computer_again():
    """“是另一个人”让号后，旧记录恢复并补新号：新号短信登录电脑成功且仍是同一个人；旧号登录不到他。"""
    with tx() as c:
        ids = company(c)
        boss = manager_of(c, ids)
        phone, fresh = new_phone(), new_phone()
        old = person(c, phone=phone, verified=True, wechat=True, name="老场长")
        old_member = join(c, ids["org"], old, status="LEFT")
        released = shadow(c, old, phone)
        newcomer = add(c, boss, ids["org"], phone, if_stopped="NEW_PERSON", name="新来的小李")["user_id"]
        owner(c)
        linked = "SELECT linked_admin_user_id AS v FROM farm.business_users WHERE user_id=%s"
        assert one(c, linked, (old,))["v"] is None
        event = "SELECT moved_admin_user_id AS v FROM farm.person_claim_events WHERE from_user_id=%s"
        assert one(c, event, (old,))["v"] == released

        as_runtime(c, boss, ids["org"])
        c.execute("SELECT farm.restore_member_phone(%s,%s)", (old_member, fresh))
        owner(c)
        c.execute("UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s", (old_member,))
        as_runtime(c, boss, ids["org"])
        flags = one(c, "SELECT * FROM farm.company_member_identity_flags() WHERE user_id=%s", (old,))
        assert flags["legacy_admin"] is False

        owner(c)
        c.execute("INSERT INTO iam.roles(role_code,name) VALUES('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING")
        c.execute("SET LOCAL SESSION AUTHORIZATION huahai_admin_login")
        login = "SELECT admin_rpc.ensure_member_shadow_account(%s,%s,'$argon2id$test') AS v"
        restored = one(c, login, (fresh, phone_hash(fresh)))["v"]
        by_old_phone = one(c, login, (phone, phone_hash(phone)))["v"]
        c.execute("SET LOCAL SESSION AUTHORIZATION DEFAULT")
        owner(c)
        # 新号登录电脑成功，账号关联的仍是恢复的这个人（另建，不是已放出的旧账号）
        assert restored is not None and restored != released
        assert one(c, linked, (old,))["v"] == restored
        # 旧号登录的是新的人自己的账号，不是恢复的人，也不是已放出的旧账号
        assert by_old_phone not in (None, restored, released)
        assert str(one(c, linked, (newcomer,))["v"]) == str(by_old_phone)
        login_name = one(c, "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (released,))["login_name"]
        assert login_name.startswith("released_")


def test_computer_change_phone_without_authenticator_syncs_farm_phone():
    with tx() as c:
        owner(c)
        assert one(c, "SELECT iam.mfa_required() AS v")["v"] is False
        ids = company(c)
        old_phone, phone = new_phone(), new_phone()
        me = person(c, phone=old_phone, verified=True, wechat=True)
        join(c, ids["org"], me)
        admin_id = shadow(c, me, old_phone, mfa=True)  # 即使登记过验证器，开关关着也不要
        token, sid = admin_session(c, admin_id)

        def change(new, **extra):
            owner(c)
            proof = uuid4()
            c.execute(
                "INSERT INTO iam.phone_proofs(proof_id,phone_hash,purpose,browser_hash) "
                "VALUES(%s,%s,'CHANGE_PHONE','browser')",
                (proof, phone_hash(new)),
            )
            c.execute("SET LOCAL ROLE huahai_admin_login")
            return one(
                c,
                "SELECT admin_rpc.phone_identity('change_phone',%s) AS v",
                (
                    Jsonb(
                        {
                            "user_id": str(admin_id),
                            "session_hash": token,
                            "phone_hash": phone_hash(new),
                            "proof_id": str(proof),
                            **extra,
                        }
                    ),
                ),
            )["v"]

        # 新号属于别的人 → PHONE_BELONGS_TO_OTHER（号码不变）
        taken = new_phone()
        person(c, phone=taken, verified=True)
        assert change(taken, phone=taken) == {"error": "PHONE_BELONGS_TO_OTHER"}
        assert change(phone) == {"error": "PHONE_REQUIRED"}  # 关联了人必须带明文号
        assert change(phone, phone=phone) == {}
        owner(c)
        assert one(c, "SELECT phone FROM farm.business_users WHERE user_id=%s", (me,))["phone"] == phone
        assert one(c, "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (admin_id,))[
            "login_name"
        ] == "sms_" + phone_hash(phone)
        assert one(c, "SELECT revoked_at FROM iam.admin_sessions WHERE session_id=%s", (sid,))["revoked_at"]


def test_migration_down_up_reapplies():
    with tx() as c:
        c.execute(strip(DOWN.read_text()))
        assert (
            one(c, "SELECT to_regprocedure('farm.add_member_by_phone(text,text,text,text,text)') AS f")["f"]
            is None
        )
        assert (
            one(
                c,
                "SELECT count(*) AS n FROM information_schema.columns WHERE table_schema='farm' "
                "AND table_name='company_join_requests' AND column_name='station_id'",
            )["n"]
            == 0
        )
        c.execute(strip(UP.read_text()))
        c.execute(strip(UP.read_text()))  # 可重复执行
        assert one(c, "SELECT to_regprocedure('farm.add_member_by_phone(text,text,text,text,text)') AS f")[
            "f"
        ]


def legacy_account(c, user, phone):
    """旧后台账号（登录名不是 sms_<摘要>）关联到这个人，并有自己的手机号身份。"""
    owner(c)
    admin_id = one(
        c,
        "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
        "VALUES(%s,'旧后台账号','$argon2id$test','ACTIVE') RETURNING user_id",
        ("legacy-" + uuid4().hex,),
    )["user_id"]
    c.execute(
        "INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(%s,%s,false)",
        (phone_hash(phone), admin_id),
    )
    c.execute("UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin_id, user))
    return admin_id


def test_new_person_requires_fully_stopped_and_never_touches_legacy_account():
    with tx() as c:
        ids = company(c)
        boss = manager_of(c, ids)
        # 1) 停用的人关联着旧后台账号 → 只能恢复，旧账号的手机号身份不动
        phone = new_phone()
        legacy_person = person(c, phone=phone, verified=True, wechat=True, name="旧账号的人")
        join(c, ids["org"], legacy_person, status="SUSPENDED")
        legacy_id = legacy_account(c, legacy_person, phone)
        as_runtime(c, boss, ids["org"])
        check = one(c, "SELECT farm.member_phone_check(%s) AS v", (phone,))["v"]
        assert (check["outcome"], check["can_be_new_person"]) == ("STOPPED", False)
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as refused:
            add(c, boss, ids["org"], phone, if_stopped="NEW_PERSON")
        assert reason(refused.value) == "NEW_PERSON_NOT_ALLOWED"
        c.execute("ROLLBACK TO SAVEPOINT s")
        owner(c)
        assert one(c, "SELECT phone_hash FROM iam.phone_identities WHERE user_id=%s", (legacy_id,))[
            "phone_hash"
        ] == (phone_hash(phone))
        # 内部清号函数本身也拒绝（调用方之外再守一道）
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as direct:
            c.execute("SELECT farm.release_person_phone(%s,%s,'RETIRE')", (legacy_person, boss))
        assert reason(direct.value) == "NEW_PERSON_NOT_ALLOWED"
        c.execute("ROLLBACK TO SAVEPOINT s")

        # 2) 停用了但仍有有效的微信侧超管任命 → 只能恢复
        phone2 = new_phone()
        appointed = person(c, phone=phone2, verified=True, wechat=True)
        member = join(c, ids["org"], appointed, status="SUSPENDED")
        owner(c)
        c.execute(
            "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
            "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
            (ids["org"], appointed, member, appointed),
        )
        as_runtime(c, boss, ids["org"])
        assert one(c, "SELECT farm.member_phone_check(%s) AS v", (phone2,))["v"]["can_be_new_person"] is False


def test_mini_program_phone_change_never_touches_legacy_computer_account():
    with tx() as c:
        ids = company(c)
        old_phone, phone = new_phone(), new_phone()
        me = person(c, phone=old_phone, verified=True, wechat=True)
        join(c, ids["org"], me)
        legacy_id = legacy_account(c, me, old_phone)
        proved(c, me, phone)
        as_runtime(c, me)
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as refused:
            c.execute("SELECT farm.change_own_phone(%s,%s)", (phone, phone_hash(phone)))
        assert reason(refused.value) == "LEGACY_ADMIN_PHONE"
        c.execute("ROLLBACK TO SAVEPOINT s")
        owner(c)
        assert one(c, "SELECT phone_hash FROM iam.phone_identities WHERE user_id=%s", (legacy_id,))[
            "phone_hash"
        ] == (phone_hash(old_phone))
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as direct:
            c.execute("SELECT admin_rpc.sync_shadow_phone(%s,%s)", (legacy_id, phone_hash(phone)))
        assert reason(direct.value) == "LEGACY_ADMIN_PHONE"
        c.execute("ROLLBACK TO SAVEPOINT s")


def test_display_name_syncs_to_shadow_account_only():
    with tx() as c:
        ids = company(c)
        phone, other_phone = new_phone(), new_phone()
        me = person(c, phone=phone, verified=True, wechat=True, name="微信昵称")
        join(c, ids["org"], me)
        admin_id = shadow(c, me, phone)
        other = person(c, phone=other_phone, verified=True, wechat=True, name="别人")
        legacy_id = legacy_account(c, other, other_phone)
        as_runtime(c, me)
        c.execute("SELECT farm.sync_shadow_display_name(%s)", (me,))
        owner(c)
        assert one(c, "SELECT display_name FROM iam.admin_users WHERE user_id=%s", (admin_id,))[
            "display_name"
        ] == ("微信昵称")
        # 不能替别人同步；旧后台账号的显示名不动
        as_runtime(c, me)
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException) as denied:
            c.execute("SELECT farm.sync_shadow_display_name(%s)", (other,))
        assert reason(denied.value) == "SCOPE_FORBIDDEN"
        c.execute("ROLLBACK TO SAVEPOINT s")
        as_runtime(c, other)
        c.execute("SELECT farm.sync_shadow_display_name(%s)", (other,))
        owner(c)
        assert one(c, "SELECT display_name FROM iam.admin_users WHERE user_id=%s", (legacy_id,))[
            "display_name"
        ] == ("旧后台账号")
