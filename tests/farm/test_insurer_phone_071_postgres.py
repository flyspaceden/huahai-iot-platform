"""保险公司与养殖公司手机号互斥（SQL 071）：养殖公司一侧所有加人路径都拒绝保险公司在用人员的手机号。
公司和人用 people_scene 的 scene 造（已提交）；保险公司和人员用 070 的平台函数在事务内造。
每个 SQL 用例在一个事务内先执行 071（可重复执行）、造数，结束回滚。
加入申请（HTTP）一段走真实运行连接，要求本机测试库已执行 071。"""

import hashlib
import json
import re
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from people_scene import command, error, new_phone, owner, scene  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/071_insurer_phone_exclusive.sql"
DOWN = ROOT / "sql/baseline/next/rollback/071_insurer_phone_exclusive_down.sql"

strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


@contextmanager
def tx():
    with owner() as c:
        try:
            c.execute(strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


def one(c, sql, params=()):
    return c.execute(sql, params).fetchone()


def reason(err):
    return str(err).split("HUAI_REASON:", 1)[-1].split(":", 1)[0].splitlines()[0].strip()


def refused(c, sql, params=()):
    """执行 sql，必须抛 HUAI_REASON；返回原因码，事务保持可用。"""
    c.execute("SAVEPOINT refused")
    with pytest.raises(psycopg.errors.RaiseException) as caught:
        c.execute(sql, params)
    c.execute("ROLLBACK TO SAVEPOINT refused")
    return reason(caught.value)


def as_runtime(c, actor, org=None):
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute(
        "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true),"
        "set_config('farm.platform_super_admin','false',true)",
        (str(actor), str(org) if org else ""),
    )


def platform(c):
    """平台超级管理员（后台账号 + 会话），本事务内有效。"""
    c.execute("RESET ROLE")
    c.execute("INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员') "
              "ON CONFLICT (role_code) DO NOTHING")
    user = one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                  "VALUES(%s,'平台超管','$argon2id$test','ACTIVE') RETURNING user_id",
               ("ins071-" + uuid4().hex,))["user_id"]
    c.execute("INSERT INTO iam.user_roles(user_id,role_id,valid_from) "
              "SELECT %s,role_id,now()-interval '1 minute' FROM iam.roles "
              "WHERE role_code='PLATFORM_SUPER_ADMIN'", (user,))
    session = one(c, "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,"
                     "idle_expires_at,absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,%s,"
                     "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
                  (user, hashlib.sha256(uuid4().bytes).hexdigest(), "b" * 64))["session_id"]
    return user, session


def as_platform(c, admin):
    user, session = admin
    c.execute("RESET ROLE")
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() "
              "AND transaction_id=txid_current()")
    c.execute("SET LOCAL session_replication_role=origin")
    c.execute(
        "INSERT INTO iam.request_capabilities(backend_pid,transaction_id,action,actor_id,session_id) "
        "VALUES(pg_backend_pid(),txid_current(),'surface.backend.access',%s,%s)",
        (user, session),
    )
    c.execute("SET LOCAL ROLE huahai_admin_login")


def cmd():
    return json.dumps({"command_id": str(uuid4())})


def insurer_member(c, admin, phone):
    """平台新建一家保险公司并加一位人员（070 的函数），返回 Member。"""
    as_platform(c, admin)
    insurer = one(c, "SELECT admin_rpc.insurer_create(%s,NULL,%s::jsonb) AS v",
                  ("保险公司" + uuid4().hex[:8], cmd()))["v"]
    member = one(c, "SELECT admin_rpc.insurer_member_add(%s,'理赔员',%s,%s::jsonb) AS v",
                 (insurer["insurer_id"], phone, cmd()))["v"]
    c.execute("RESET ROLE")
    return member


def proved(c, user, phone):
    """本人刚用过（已消费）这个号码的短信验证码。"""
    c.execute("RESET ROLE")
    c.execute(
        "INSERT INTO farm.phone_bind_challenges(challenge_id,user_id,phone,code_hash,delivered,expires_at,"
        "consumed_at) VALUES(%s,%s,%s,'x',true,now()+interval '5 minutes',now())",
        (uuid4().hex + uuid4().hex, user, phone),
    )


ADD = "SELECT farm.add_member_by_phone('示例成员甲',%s,'FARMER','SCOPED',NULL) AS v"


def test_farm_cannot_add_active_insurer_phone(scene):  # noqa: F811
    boss = scene.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    scene.person("待改号", "FARMER", wechat=False)
    org, phone = scene.ids.org, new_phone()
    with tx() as c:
        insurer_member(c, platform(c), phone)
        as_runtime(c, boss, org)
        assert one(c, "SELECT farm.member_phone_check(%s) AS v", (phone,))["v"]["outcome"] == "INSURER"
        assert refused(c, ADD, (phone,)) == "PHONE_NOT_ADDABLE"
        # 改号走同一判定：不能改成保险人员的号码
        assert refused(c, "SELECT farm.edit_member_profile(%s,NULL,%s)",
                       (scene.ids.members["待改号"], phone)) == "PHONE_BELONGS_TO_OTHER"


def test_open_company_refuses_insurer_phone(scene):  # noqa: F811
    phone = new_phone()
    with tx() as c:
        admin = platform(c)
        insurer_member(c, admin, phone)
        c.execute("INSERT INTO iam.permissions(permission_code,resource,action) "
                  "VALUES('organization:update','organization','update') ON CONFLICT DO NOTHING")
        c.execute("INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
                  "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' "
                  "AND p.permission_code='organization:update' ON CONFLICT DO NOTHING")
        token = hashlib.sha256(uuid4().bytes).hexdigest()
        session = one(c, "INSERT INTO iam.admin_sessions(session_family_id,user_id,user_version,token_hash,"
                         "csrf_hash,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
                         "SELECT gen_random_uuid(),user_id,version,%s,%s,now()+interval '1 hour',"
                         "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s "
                         "RETURNING session_id", (token, "f" * 64, admin[0]))["session_id"]
        c.execute("INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
                  "VALUES(%s,%s,%s,now())", (token, session, "f" * 64))
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() "
                  "AND transaction_id=txid_current()")
        c.execute("SET LOCAL session_replication_role=origin")
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        c.execute("SELECT iam.authorize_request(%s,'organization.create',NULL,NULL)", (token,))
        code = refused(c, "SELECT admin_rpc.open_company(%s,'张开通',%s,%s,'$argon2id$test-only',%s)",
                       ("开通测试公司-" + uuid4().hex[:8], phone, hashlib.sha256(phone.encode()).hexdigest(),
                        uuid4()))
        c.execute("RESET SESSION AUTHORIZATION")
        assert code == "PHONE_BELONGS_TO_INSURER"


def test_farm_person_cannot_claim_insurer_phone(scene):  # noqa: F811
    me = scene.person("东平养殖员", "FARMER", phone=new_phone())
    farm_phone = new_phone()
    farm_other = scene.person("被并的人", "FARMER", phone=farm_phone, wechat=False)
    insurer_phone = new_phone()
    with tx() as c:
        admin = platform(c)
        insurer = insurer_member(c, admin, insurer_phone)
        # 养殖公司的人绑定保险人员的手机号 → 冲突，成员关系原样不动
        proved(c, me, insurer_phone)
        as_runtime(c, me)
        assert one(c, "SELECT farm.phone_claim_outcome(%s) AS v", (insurer_phone,))["v"] == "CONFLICT"
        claim = "SELECT farm.claim_person_by_phone(%s)"
        assert refused(c, claim, (insurer_phone,)) == "PHONE_BELONGS_TO_OTHER"
        c.execute("RESET ROLE")
        assert str(one(c, "SELECT user_id FROM farm.company_memberships WHERE membership_id=%s",
                   (scene.ids.members["东平养殖员"],))["user_id"]) == me

        # 反向：保险人员绑定养殖公司在用人员（没验证过的空壳）的手机号 → 冲突，不把成员关系并到保险人员身上
        c.execute("UPDATE farm.business_users SET phone_verified_at=NULL WHERE user_id=%s", (farm_other,))
        proved(c, insurer["user_id"], farm_phone)
        as_runtime(c, insurer["user_id"])
        assert one(c, "SELECT farm.phone_claim_outcome(%s) AS v", (farm_phone,))["v"] == "CONFLICT"
        c.execute("RESET ROLE")
        assert str(one(c, "SELECT user_id FROM farm.company_memberships WHERE membership_id=%s",
                   (scene.ids.members["被并的人"],))["user_id"]) == farm_other


def test_blank_wechat_person_claims_precreated_insurer_person():
    phone = new_phone()
    with tx() as c:
        insurer = insurer_member(c, platform(c), phone)
        blank = uuid4()
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'新用户')", (blank,))
        c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-071',%s)",
                  (blank, "openid-" + blank.hex))
        proved(c, blank, phone)
        as_runtime(c, blank)
        assert one(c, "SELECT farm.phone_claim_outcome(%s) AS v", (phone,))["v"] == "CLAIM"
        claimed = one(c, "SELECT farm.claim_person_by_phone(%s) AS v", (phone,))["v"]
        assert str(claimed) == insurer["user_id"]
        c.execute("RESET ROLE")
        assert one(c, "SELECT farm.person_is_active_insurer(%s) AS v", (claimed,))["v"] is True


def test_stopped_farm_person_turned_insurer_claims_own_phone(scene):  # noqa: F811
    """曾在养殖公司、现已全部停用、又被平台加为保险人员：用新微信认领自己的号 → 认领回本人，不清号让出。"""
    phone = new_phone()
    old = scene.person("旧养殖户", "FARMER", phone=phone, status="SUSPENDED")
    with tx() as c:
        insurer = insurer_member(c, platform(c), phone)
        assert insurer["user_id"] == old
        blank = uuid4()
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'新用户')", (blank,))
        c.execute("INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-071',%s)",
                  (blank, "openid-" + blank.hex))
        proved(c, blank, phone)
        as_runtime(c, blank)
        assert one(c, "SELECT farm.phone_claim_outcome(%s) AS v", (phone,))["v"] in {"CLAIM", "REBIND"}
        assert str(one(c, "SELECT farm.claim_person_by_phone(%s) AS v", (phone,))["v"]) == old
        c.execute("RESET ROLE")
        assert one(c, "SELECT farm.person_is_active_insurer(%s) AS v", (old,))["v"] is True
        assert one(c, "SELECT phone FROM farm.business_users WHERE user_id=%s", (old,))["phone"] == phone
        assert str(one(c, "SELECT user_id FROM farm.insurer_members WHERE insurer_member_id=%s",
                       (insurer["insurer_member_id"],))["user_id"]) == old
        # 清号函数自己也守一道
        release = "SELECT farm.release_person_phone(%s,%s,'RETIRE')"
        assert refused(c, release, (old, blank)) == "NEW_PERSON_NOT_ALLOWED"


def test_farm_cannot_unbind_or_rename_insurer_person(scene):  # noqa: F811
    """曾在本公司、现已停用并成为保险人员的人：本公司超管不能解绑他的微信、改他的姓名 / 手机号（只由平台做）。"""
    boss = scene.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    phone = new_phone()
    old = scene.person("旧养殖户", "FARMER", phone=phone, status="SUSPENDED")
    member = scene.ids.members["旧养殖户"]
    with tx() as c:
        assert insurer_member(c, platform(c), phone)["user_id"] == old
        as_runtime(c, boss, scene.ids.org)
        assert refused(c, "SELECT farm.unbind_member_wechat(%s)", (member,)) == "PERSON_ACTIVE_ELSEWHERE"
        assert refused(c, "SELECT farm.edit_member_profile(%s,'改个名',NULL)", (member,)) == "PERSON_ACTIVE_ELSEWHERE"
        assert refused(c, "SELECT farm.edit_member_profile(%s,NULL,%s)",
                       (member, new_phone())) == "PERSON_ACTIVE_ELSEWHERE"
        c.execute("RESET ROLE")
        assert one(c, "SELECT count(*) AS n FROM farm.wechat_identities WHERE user_id=%s", (old,))["n"] > 0
        assert one(c, "SELECT display_name FROM farm.business_users WHERE user_id=%s",
                   (old,))["display_name"] != "改个名"


def test_membership_insert_for_insurer_person_is_blocked(scene):  # noqa: F811
    org = scene.ids.org
    with tx() as c:
        insurer = insurer_member(c, platform(c), new_phone())
        user = insurer["user_id"]
        insert = ("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
                  "VALUES(%s,%s,'FARMER','SCOPED',%s) RETURNING membership_id")
        assert refused(c, insert, (org, user, "ACTIVE")) == "PHONE_NOT_ADDABLE"
        # 停用状态的成员关系不算在用，可以写；改回在用同样被拦（批准申请 / 恢复走这条）
        member = one(c, insert, (org, user, "SUSPENDED"))["membership_id"]
        assert refused(c, "UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s",
                       (member,)) == "PHONE_NOT_ADDABLE"
        # 把别人的在用成员关系挪到保险人员名下（改 user_id）同样被拦
        farmer = one(c, "INSERT INTO farm.business_users(display_name) VALUES('养殖员') "
                        "RETURNING user_id")["user_id"]
        active = one(c, insert, (org, farmer, "ACTIVE"))["membership_id"]
        assert refused(c, "UPDATE farm.company_memberships SET user_id=%s WHERE membership_id=%s",
                       (user, active)) == "PHONE_NOT_ADDABLE"

    # 加入申请：保险公司在用人员不能申请加入养殖公司（真实运行连接，数据需提交）
    phone = new_phone()
    applicant = scene.person("保险申请人", phone=phone)
    with owner() as c:
        insurer_id = one(c, "INSERT INTO farm.insurers(name) VALUES(%s) RETURNING insurer_id",
                         ("申请测试保险" + uuid4().hex[:8],))["insurer_id"]
        c.execute("INSERT INTO farm.insurer_members(insurer_id,user_id) VALUES(%s,%s)",
                  (insurer_id, applicant))
    response = scene.client("保险申请人").post(
        f"/api/iot/farm/v1/companies/{org}/join-requests", json=command(applicant_name="保险申请人"))
    assert error(response, 409) == "PHONE_NOT_ADDABLE"
    assert response.json()["error"]["message"] == "这个手机号不能添加，请联系平台"


def test_suspended_insurer_member_phone_is_addable_again(scene):  # noqa: F811
    boss = scene.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    phone = new_phone()
    with tx() as c:
        admin = platform(c)
        member = insurer_member(c, admin, phone)
        as_platform(c, admin)
        c.execute("SELECT admin_rpc.insurer_member_update(%s,'{\"status\":\"SUSPENDED\"}'::jsonb,%s::jsonb)",
                  (member["insurer_member_id"], cmd()))
        as_runtime(c, boss, scene.ids.org)
        added = one(c, ADD, (phone,))["v"]
        assert added["outcome"] == "ADDED_EXISTING" and added["user_id"] == member["user_id"]


def test_migration_071_round_trip():
    def state(c):
        c.execute("RESET ROLE")
        return one(c, """SELECT
            EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid='farm.company_memberships'::regclass
                    AND tgname='guard_insurer_membership') AS trigger,
            to_regprocedure('farm.guard_insurer_membership()') IS NOT NULL AS guard,
            has_function_privilege('huahai_farm_runtime','farm.person_is_active_insurer(uuid)','EXECUTE')
              AS grant,
            (SELECT count(*) FROM pg_proc p
             WHERE p.prosrc ILIKE '%%insurer%%'
               AND p.oid IN ('farm.member_phone_outcome(uuid,text)'::regprocedure,
                             'farm.add_member_by_phone(text,text,text,text,text)'::regprocedure,
                             'farm.phone_claim_outcome(text)'::regprocedure,
                             'admin_rpc.provision_company_super_admin(uuid,text,text,text,text,uuid)'::regprocedure,
                             'farm.release_person_phone(uuid,uuid,text)'::regprocedure,
                             'farm.unbind_member_wechat(uuid)'::regprocedure,
                             'farm.edit_member_profile(uuid,text,text)'::regprocedure)
            ) AS patched""")

    with tx() as c:
        assert state(c) == {"trigger": True, "guard": True, "grant": True, "patched": 7}
        c.execute(strip(DOWN.read_text()))
        c.execute(strip(DOWN.read_text()))  # 可重复执行
        assert state(c) == {"trigger": False, "guard": False, "grant": False, "patched": 0}
        c.execute(strip(UP.read_text()))
        c.execute(strip(UP.read_text()))  # 可重复执行
        assert state(c) == {"trigger": True, "guard": True, "grant": True, "patched": 7}


def committed_insurer(user_id):
    """把一个已提交的人加为保险公司在用人员（直接写表并提交：HTTP 走另一条运行连接，要看得到）。"""
    with owner() as c:
        insurer_id = one(c, "INSERT INTO farm.insurers(name) VALUES(%s) RETURNING insurer_id",
                         ("接口测试保险" + uuid4().hex[:8],))["insurer_id"]
        c.execute("INSERT INTO farm.insurer_members(insurer_id,user_id) VALUES(%s,%s)", (insurer_id, user_id))


def test_http_company_admin_adding_insurer_phone_is_409(scene):  # noqa: F811
    scene.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    phone = new_phone()
    committed_insurer(scene.person("保险人员", phone=phone))
    boss = scene.client("超管")
    checked = boss.post(scene.path("/members/phone-check"), json={"phone": phone})
    # 对养殖公司一侧只给中性结果：不能区分“保险人员”和其他不能加的号
    assert checked.status_code == 200 and checked.json()["data"] == {"outcome": "NOT_ADDABLE"}
    assert "INSURER" not in checked.text and "保险" not in checked.text
    response = boss.post(scene.path("/members"), json=command(
        display_name="示例成员甲", phone=phone, role_code="FARMER",
        scope={"mode": "UNITS", "unit_ids": scene.ids.units["east"][:1]}))
    assert error(response, 409) == "PHONE_NOT_ADDABLE"
    assert response.json()["error"]["message"] == "这个手机号不能添加，请联系平台"


def test_http_approving_old_join_request_of_insurer_is_409(scene):  # noqa: F811
    scene.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    applicant = scene.person("老申请人", phone=new_phone())
    made = scene.client("老申请人").post(f"/api/iot/farm/v1/companies/{scene.ids.org}/join-requests",
                                     json=command(applicant_name="老申请人"))
    assert made.status_code == 201, made.text
    request = made.json()["data"]
    committed_insurer(applicant)  # 申请之后才被平台加为保险人员
    response = scene.client("超管").post(
        scene.path(f"/join-requests/{request['request_id']}/decision"),
        json=command(expected_version=request["version"], decision="APPROVED", role_code="FARMER",
                     scope={"mode": "UNITS", "unit_ids": scene.ids.units["east"][:1]}))
    assert error(response, 409) == "PHONE_NOT_ADDABLE"
    assert response.json()["error"]["message"] == "这个手机号不能添加，请联系平台"
    with owner() as c:
        assert one(c, "SELECT count(*) AS n FROM farm.company_memberships WHERE user_id=%s",
                   (applicant,))["n"] == 0
        assert one(c, "SELECT status FROM farm.company_join_requests WHERE request_id=%s",
                   (request["request_id"],))["status"] == "PENDING"
