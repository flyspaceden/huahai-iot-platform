"""添加人员（第四期 F4 / F5 / F7）：按手机号的四种结果、恢复时补手机号。只测主流程。"""

from uuid import uuid4

from people_scene import command, data, error, new_phone, owner, scene  # noqa: F401


def add(client, s, phone, *, role="FARMER", name="示例成员甲", **extra):
    scope = {"mode": "UNITS", "unit_ids": s.ids.units["east"][:1]}
    return client.post(
        s.path("/members"), json=command(display_name=name, phone=phone, role_code=role, scope=scope, **extra)
    )


def check(client, s, phone):
    return data(client.post(s.path("/members/phone-check"), json={"phone": phone}))


def test_add_member_four_outcomes(scene):  # noqa: F811
    s = scene
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    boss = s.client("超管")

    # NEW → CREATED：未验证、没绑微信
    phone = new_phone()
    assert check(boss, s, phone) == {"outcome": "NEW"}
    created = data(add(boss, s, phone), 201)
    member = created["member"]
    assert created["outcome"] == "CREATED" and member["display_name"] == "示例成员甲"
    assert member["phone_masked"] == phone[:6] + "****" + phone[-4:]
    assert member["wechat_bound"] is False and member["phone_verified"] is False
    assert member["scope"]["mode"] == "UNITS" and member["can_manage"] is True and member["is_self"] is False

    # ACTIVE_HERE：拒绝新增，提示姓名与职责
    judged = check(boss, s, phone)
    assert judged["outcome"] == "ACTIVE_HERE" and judged["display_name"] == "示例成员甲"
    assert judged["member"]["membership_id"] == member["membership_id"]
    refused = add(boss, s, phone)
    assert error(refused, 409) == "PHONE_ACTIVE_HERE"
    assert refused.json()["error"]["message"] == "这个手机号已在本公司：示例成员甲、养殖员"

    # SAME_PERSON：别家公司在用的人 → 同一个人加入本公司
    other_phone = new_phone()
    someone = uuid4()
    with owner() as c:
        other_org = uuid4()
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'别家公司')", (other_org,))
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,phone,phone_verified_at) "
            "VALUES(%s,'别家的人',%s,now())",
            (someone, other_phone),
        )
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code) VALUES(%s,%s,'FARMER')",
            (other_org, someone),
        )
    assert check(boss, s, other_phone) == {"outcome": "SAME_PERSON"}
    same = data(add(boss, s, other_phone, name="随便填"), 201)
    assert same["outcome"] == "ADDED_EXISTING" and same["member"]["user_id"] == str(someone)
    assert same["member"]["display_name"] == "别家的人"  # 不改已有的人的姓名

    # 本公司停用 → 必须选择；别家仍在用 → 只能恢复；恢复用本次的职责，个人调整清空
    membership = same["member"]["membership_id"]
    with owner() as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) VALUES(%s,%s,'production.harvest',true,%s)",
            (s.ids.org, membership, someone),
        )
    stop = boss.patch(
        s.path(f"/members/{membership}"),
        json=command(expected_version=same["member"]["version"], status="SUSPENDED"),
    )
    data(stop)
    judged = check(boss, s, other_phone)
    assert (judged["outcome"], judged["stopped_here"], judged["can_be_new_person"]) == (
        "STOPPED",
        True,
        False,
    )
    assert error(add(boss, s, other_phone), 409) == "PHONE_STOPPED_CHOICE_REQUIRED"
    assert error(add(boss, s, other_phone, if_stopped="NEW_PERSON"), 409) == "NEW_PERSON_NOT_ALLOWED"
    restored = data(add(boss, s, other_phone, role="OBSERVER", if_stopped="RESTORE"), 201)
    assert restored["outcome"] == "RESTORED" and restored["member"]["membership_id"] == membership
    assert restored["member"]["status"] == "ACTIVE" and restored["member"]["role_code"] == "OBSERVER"
    with owner() as c:
        assert (
            c.execute(
                "SELECT count(*) AS n FROM farm.member_permission_overrides WHERE membership_id=%s",
                (membership,),
            ).fetchone()["n"]
            == 0
        )


def test_new_person_then_restore_old_person_needs_new_phone(scene):  # noqa: F811
    s = scene
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    s.person("东平场长", "MANAGER", phone=new_phone(), scopes=[("station", s.ids.east)])
    boss, sm = s.client("超管"), s.client("东平场长")

    phone = new_phone()
    old = data(add(sm, s, phone, name="老王"), 201)["member"]
    stopped = data(
        sm.patch(
            s.path(f"/members/{old['membership_id']}"),
            json=command(expected_version=old["version"], status="SUSPENDED"),
        )
    )
    judged = check(sm, s, phone)
    assert (judged["outcome"], judged["can_be_new_person"]) == ("STOPPED", True)
    # 是另一个人：旧人的号码清掉（历史留着），新的人拿到号
    fresh = data(add(sm, s, phone, name="小李", if_stopped="NEW_PERSON"), 201)
    assert fresh["outcome"] == "NEW_PERSON" and fresh["member"]["user_id"] != old["user_id"]
    assert fresh["member"]["phone_masked"].endswith(phone[-4:])
    old_now = data(boss.get(s.path(f"/members/{old['membership_id']}")))
    assert old_now["phone_masked"] is None and old_now["status"] == "SUSPENDED"

    # 恢复老王：不带号 → 要号；带的号是别人的 → 拒绝；带新号 → 恢复成功
    path = s.path(f"/members/{old['membership_id']}")
    body = dict(expected_version=stopped["version"], status="ACTIVE")
    assert error(sm.patch(path, json=command(**body)), 409) == "PHONE_REQUIRED_FOR_RESTORE"
    assert error(sm.patch(path, json=command(**body, phone=phone)), 409) == "PHONE_BELONGS_TO_OTHER"
    new = new_phone()
    assert data(sm.patch(path, json=command(**body, phone=new)))["status"] == "ACTIVE"
    assert data(boss.get(path))["phone_masked"].endswith(new[-4:])


def left_elsewhere(phone, name):
    """一个只在别家公司待过（已离开）的人：号码可让给新的人，但本公司从没有过他。"""
    person = uuid4()
    with owner() as c:
        other_org = uuid4()
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'别家公司')", (other_org,))
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,phone,phone_verified_at) VALUES(%s,%s,%s,now())",
            (person, name, phone),
        )
        c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,status) "
            "VALUES(%s,%s,'FARMER','LEFT')",
            (other_org, person),
        )
    return person


def test_phone_check_hides_name_of_person_from_other_company(scene):  # noqa: F811
    s = scene
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    boss = s.client("超管")
    phone = new_phone()
    left_elsewhere(phone, "别家老赵")
    judged = check(boss, s, phone)
    assert judged["outcome"] == "STOPPED" and "display_name" not in judged and "member" not in judged
    # 旧主人没在本公司待过：公司超管能选“是另一个人”，场长不能（用户决定 6）
    s.person("东平场长", "MANAGER", phone=new_phone(), scopes=[("station", s.ids.east)])
    assert judged["new_person_allowed"] is True
    assert check(s.client("东平场长"), s, phone)["new_person_allowed"] is False
    refused = add(boss, s, phone)
    assert error(refused, 409) == "PHONE_STOPPED_CHOICE_REQUIRED"
    message = refused.json()["error"]["message"]
    assert "别家老赵" not in message and message.startswith("这个手机号以前在别的公司用过")
