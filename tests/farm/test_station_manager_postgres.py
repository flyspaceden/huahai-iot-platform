"""§5.6 实测矩阵（第四期 Task 2）：场长只能管本基地的人，越界一律由服务端拒绝——新接口与旧接口都一样。
平台超管（进入公司）/ 公司超管 / 东平场长各走一遍；只测主流程与越界。"""

from uuid import uuid4

from people_scene import command, data, error, new_phone, owner, scene, standard_people  # noqa: F401


def units(s, key, n=1):
    return {"mode": "UNITS", "unit_ids": s.ids.units[key][:n]}


def stations(*ids):
    return {"mode": "STATIONS", "station_ids": list(ids)}


def add(client, s, scope, role="FARMER", **extra):
    return client.post(
        s.path("/members"),
        json=command(display_name="新员工", phone=new_phone(), role_code=role, scope=scope, **extra),
    )


def assign(client, s, name, role, scope):
    return client.put(
        s.path(f"/members/{s.ids.members[name]}/assignment"),
        json=command(expected_version=s.version(name), role_code=role, scope=scope),
    )


def patch(client, s, name, status, **extra):
    return client.patch(
        s.path(f"/members/{s.ids.members[name]}"),
        json=command(expected_version=s.version(name), status=status, **extra),
    )


def test_add_and_assign_matrix(scene):  # noqa: F811
    s = scene
    standard_people(s)
    ids = s.ids
    actors = {"platform": s.client("platform"), "super": s.client("超管"), "sm": s.client("东平场长")}

    # 添加养殖员到东平：三方都能
    for client in actors.values():
        item = data(add(client, s, units(s, "east")), 201)["member"]
        assert item["scope"]["mode"] == "UNITS" and item["role_code"] == "FARMER"
    # 添加到西平 / 全公司：场长不行；超管可以
    assert error(add(actors["sm"], s, units(s, "west")), 403) == "SCOPE_OUTSIDE_STATION"
    assert error(add(actors["sm"], s, {"mode": "ALL_COMPANY"}), 403) == "SCOPE_OUTSIDE_STATION"
    assert error(add(actors["sm"], s, stations(ids.west)), 403) == "SCOPE_OUTSIDE_STATION"
    data(add(actors["super"], s, {"mode": "ALL_COMPANY"}), 201)
    # 添加 / 改成场长：场长不行
    assert error(add(actors["sm"], s, stations(ids.east), role="MANAGER"), 403) == "ROLE_NOT_ASSIGNABLE"
    data(add(actors["platform"], s, stations(ids.east), role="MANAGER"), 201)
    assert (
        error(assign(actors["sm"], s, "东平养殖员", "MANAGER", stations(ids.east)), 403)
        == "ROLE_NOT_ASSIGNABLE"
    )
    # 公司超级管理员只在公司设置里加
    assert error(add(actors["super"], s, None, role="COMPANY_ADMIN"), 409) == "SUPER_ADMIN_ROLE_RESERVED"
    # 场长 / 仓管员不能“指定的塘”
    assert error(add(actors["super"], s, units(s, "east"), role="WAREHOUSE"), 422) == "SCOPE_MODE_NOT_ALLOWED"
    assert error(add(actors["super"], s, None), 422) == "SCOPE_REQUIRED"

    # 改东平养殖员的职责和塘（塘都在东平）：三方都能
    for client in actors.values():
        item = data(assign(client, s, "东平养殖员", "TECHNICIAN", units(s, "east", 2)))["member"]
        assert item["role_code"] == "TECHNICIAN" and sorted(item["scope"]["unit_ids"]) == sorted(
            ids.units["east"]
        )
    # 东平 + 西平都有塘的人：场长不行，超管可以
    assert (
        error(assign(actors["sm"], s, "跨基地技术员", "FARMER", units(s, "east")), 403)
        == "MEMBER_OUTSIDE_STATION"
    )
    data(assign(actors["super"], s, "跨基地技术员", "FARMER", units(s, "east")))
    # 另一位东平场长 / 公司超管：场长不行；超管可改场长（守卫照旧）
    assert (
        error(assign(actors["sm"], s, "东平场长二", "FARMER", units(s, "east")), 403) == "ROLE_NOT_ASSIGNABLE"
    )
    assert error(assign(actors["sm"], s, "超管", "FARMER", units(s, "east")), 403) == "ROLE_NOT_ASSIGNABLE"
    data(assign(actors["super"], s, "东平场长二", "MANAGER", stations(ids.east, ids.west)))
    # 改自己：谁都不行
    assert (
        error(assign(actors["sm"], s, "东平场长", "MANAGER", stations(ids.east)), 403) == "CANNOT_CHANGE_SELF"
    )
    assert (
        error(assign(actors["super"], s, "超管", "MANAGER", stations(ids.east)), 403) == "CANNOT_CHANGE_SELF"
    )


def test_stop_restore_unbind_and_old_endpoints(scene):  # noqa: F811
    s = scene
    standard_people(s)
    ids = s.ids
    sm, boss, platform = s.client("东平场长"), s.client("超管"), s.client("platform")

    # 停用 / 恢复东平养殖员：三方都能
    for client in (platform, boss, sm):
        assert data(patch(client, s, "东平养殖员", "SUSPENDED"))["status"] == "SUSPENDED"
        assert data(patch(client, s, "东平养殖员", "ACTIVE"))["status"] == "ACTIVE"
    assert error(patch(sm, s, "东平场长", "SUSPENDED"), 403) == "CANNOT_CHANGE_SELF"
    assert error(patch(boss, s, "超管", "SUSPENDED"), 403) == "CANNOT_CHANGE_SELF"
    assert error(patch(sm, s, "西平养殖员", "SUSPENDED"), 403) == "MEMBER_OUTSIDE_STATION"

    # 解除东平养殖员微信：三方都能（第二次起本来就没绑，幂等成功）
    for client in (platform, boss, sm):
        item = data(
            client.post(
                s.path(f"/members/{ids.members['东平养殖员']}/wechat-unbind"),
                json=command(expected_version=s.version("东平养殖员")),
            )
        )["member"]
        assert item["wechat_bound"] is False
    assert (
        error(
            sm.post(
                s.path(f"/members/{ids.members['西平养殖员']}/wechat-unbind"),
                json=command(expected_version=s.version("西平养殖员")),
            ),
            403,
        )
        == "MEMBER_OUTSIDE_STATION"
    )

    # 场长绕开新界面直接调旧接口：把东平养殖员改到西平 → 拒绝；改在东平内 → 可以
    scopes = s.path(f"/members/{ids.members['东平养殖员']}/scopes")
    assert (
        error(
            sm.put(
                scopes,
                json=command(
                    expected_version=s.version("东平养殖员"), scopes=[{"unit_id": ids.units["west"][0]}]
                ),
            ),
            403,
        )
        == "SCOPE_OUTSIDE_STATION"
    )
    data(
        sm.put(
            scopes, json=command(expected_version=s.version("东平养殖员"), scopes=[{"station_id": ids.east}])
        )
    )
    assert (
        error(
            sm.put(
                s.path(f"/members/{ids.members['西平养殖员']}/scopes"),
                json=command(expected_version=s.version("西平养殖员"), scopes=[{"station_id": ids.east}]),
            ),
            403,
        )
        == "MEMBER_OUTSIDE_STATION"
    )
    assert (
        error(
            sm.post(
                s.path(f"/members/{ids.members['西平养殖员']}/configuration"),
                json=command(expected_version=s.version("西平养殖员"), role_code="OBSERVER"),
            ),
            403,
        )
        == "MEMBER_OUTSIDE_STATION"
    )
    assert sm.get(s.path(f"/members/{ids.members['西平养殖员']}/scopes")).status_code == 404
    # 旧接口：纳入后台员工、个人调整、公开申请开关 → 场长一律 403；超管照常
    assert (
        sm.post(
            s.path("/members/from-admin"),
            json=command(admin_user_id=ids.platform_admin, role_code="FARMER", scope_mode="SCOPED"),
        ).status_code
        == 403
    )
    adjustments = s.path(f"/members/{ids.members['东平养殖员']}/adjustments")
    assert (
        sm.put(
            adjustments, json={"expected_version": s.version("东平养殖员"), "adjust": {"harvest": True}}
        ).status_code
        == 403
    )
    assert (
        boss.put(
            adjustments, json={"expected_version": s.version("东平养殖员"), "adjust": {"harvest": True}}
        ).status_code
        == 200
    )
    directory = data(boss.get(s.path("/directory-settings")))
    body = command(expected_version=directory["version"], public_join_enabled=False)
    assert sm.patch(s.path("/directory-settings"), json=body).status_code == 403
    assert data(boss.patch(s.path("/directory-settings"), json=body))["public_join_enabled"] is False
    # 场长看到的可选资源只有本基地
    resources = data(sm.get(s.path("/permission-resources")))
    assert [row["station_id"] for row in resources["stations"]] == [ids.east]
    assert {row["unit_id"] for row in resources["units"]} == set(ids.units["east"])


def test_member_list_authority_and_join_requests(scene):  # noqa: F811
    s = scene
    standard_people(s)
    ids = s.ids
    sm, boss = s.client("东平场长"), s.client("超管")

    authority = data(sm.get(s.path("/me/member-authority")))
    assert authority["kind"] == "STATION_MANAGER" and authority["station_ids"] == [ids.east]
    assert authority["can_adjust"] is False and "MANAGER" not in authority["assignable_roles"]
    boss_authority = data(boss.get(s.path("/me/member-authority")))
    assert boss_authority["kind"] == "SUPER_ADMIN" and "COMPANY_ADMIN" in boss_authority["assignable_roles"]
    assert data(s.client("东平养殖员").get(s.path("/me/member-authority")))["kind"] == "NONE"

    listed = {row["display_name"]: row for row in data(sm.get(s.path("/members")))["items"]}
    assert "西平养殖员" not in listed and "西平场长" not in listed and "超管" not in listed
    assert listed["东平场长二"]["can_manage"] is False and listed["跨基地技术员"]["can_manage"] is False
    assert listed["东平养殖员"]["can_manage"] is True and listed["东平场长"]["is_self"] is True
    assert (
        listed["东平养殖员"]["phone_masked"].count("*") == 4 and listed["东平养殖员"]["wechat_bound"] is True
    )
    assert sm.get(s.path(f"/members/{ids.members['西平养殖员']}")).status_code == 404
    assert len(data(boss.get(s.path("/members")))["items"]) == 7

    # 三个申请：东平、西平、不带基地（旧版小程序）
    requests, phones = {}, {}
    for label, station in (("东平", ids.east), ("西平", ids.west), ("无基地", None)):
        phones[label] = new_phone()
        applicant = s.person("申请人" + label, phone=phones[label])
        joiner = s.client("申请人" + label)
        body = command(applicant_name="申请人" + label, **({"station_id": station} if station else {}))
        made = data(joiner.post(f"/api/iot/farm/v1/companies/{ids.org}/join-requests", json=body), 201)
        assert made["station_id"] == station and made["station_name"] == (label + "基地" if station else None)
        requests[label] = made
        assert applicant
    mine = data(s.client("申请人东平").get("/api/iot/farm/v1/me/join-requests"))["items"]
    assert mine[0]["station_name"] == "东平基地"
    stations_list = data(s.client("申请人东平").get(f"/api/iot/farm/v1/companies/{ids.org}/join-stations"))
    assert [row["name"] for row in stations_list["items"]] == ["东平基地", "西平基地"]
    s.person("乱选申请人", phone=new_phone())
    bad = command(applicant_name="乱选申请人", station_id=str(uuid4()))  # 不是这家公司的基地
    assert (
        error(
            s.client("乱选申请人").post(f"/api/iot/farm/v1/companies/{ids.org}/join-requests", json=bad), 422
        )
        == "JOIN_STATION_INVALID"
    )

    pending = {row["request_id"] for row in data(sm.get(s.path("/join-requests?status=PENDING")))["items"]}
    assert pending == {requests["东平"]["request_id"]}
    assert len(data(boss.get(s.path("/join-requests?status=PENDING")))["items"]) == 3
    assert data(sm.get(s.path("/me/member-authority")))["pending_count"] == 1

    def decide(client, label, **extra):
        return client.post(
            s.path(f"/join-requests/{requests[label]['request_id']}/decision"),
            json=command(
                expected_version=requests[label]["version"], decision="APPROVED", role_code="FARMER", **extra
            ),
        )

    assert decide(sm, "西平", scope=units(s, "west")).status_code == 404
    assert decide(sm, "无基地", scope=units(s, "east")).status_code == 404
    approved = data(decide(sm, "东平", scope=units(s, "east", 2)))
    assert (
        approved["member"]["scope"]["mode"] == "UNITS" and len(approved["member"]["scope"]["unit_ids"]) == 2
    )
    data(decide(boss, "无基地", scope=units(s, "west")))
    # 场长拿不到申请人完整手机号（通过结果、人员行），搜索只认后四位
    assert "contact_phone" not in approved and "contact_phone" not in approved["member"]
    assert all("contact_phone" not in row for row in data(sm.get(s.path("/members")))["items"])
    phone = phones["东平"]
    assert not data(boss.get(s.path("/members"), params={"q": phone}))["items"]
    assert data(boss.get(s.path("/members"), params={"q": phone[-4:]}))["items"]
    assert data(s.client("platform").get(s.path("/members")))["items"]


def test_station_manager_reapproval_cannot_keep_old_scope(scene):  # noqa: F811
    from fastapi.testclient import TestClient
    from people_scene import _session

    s = scene
    standard_people(s)
    ids = s.ids
    sm = s.client("东平场长")
    s.person("停用全公司", "FARMER", phone=new_phone(), scope_mode="ALL_COMPANY", status="SUSPENDED")
    s.person("停用西平", "FARMER", phone=new_phone(), scopes=[("station", ids.west)], status="SUSPENDED")
    s.person(
        "停用东平", "FARMER", phone=new_phone(), scopes=[("unit", ids.units["east"][0])], status="SUSPENDED"
    )

    def apply(name):
        token = _session(ids.people[name], None)  # 停用的人没有公司会话：用本人身份申请
        joiner = TestClient(s.app, headers={"Authorization": "Bearer " + token})
        return data(
            joiner.post(
                f"/api/iot/farm/v1/companies/{ids.org}/join-requests",
                json=command(applicant_name=name, station_id=ids.east),
            ),
            201,
        )

    def approve(request, **extra):
        return sm.post(
            s.path(f"/join-requests/{request['request_id']}/decision"),
            json=command(
                expected_version=request["version"], decision="APPROVED", role_code="FARMER", **extra
            ),
        )

    # 原范围是全公司 / 在西平：东平场长不能把他恢复成在用（会保留原范围）
    for name in ("停用全公司", "停用西平"):
        assert error(approve(apply(name), scope=units(s, "east")), 403) == "MEMBER_OUTSIDE_STATION"
    # 旧字段（scope_mode / scopes）不再接受
    east = apply("停用东平")
    assert error(approve(east, scope_mode="SCOPED", scopes=[{"unit_id": ids.units["east"][0]}]), 422) == (
        "SCOPE_FIELD_NOT_ALLOWED"
    )
    assert error(approve(east), 422) == "SCOPE_REQUIRED"
    # 原范围在东平：可以恢复，范围整体替换成这次选的东平的塘
    item = data(approve(east, scope=units(s, "east", 2)))["member"]
    assert item["status"] == "ACTIVE" and item["scope"]["mode"] == "UNITS"
    assert sorted(item["scope"]["unit_ids"]) == sorted(ids.units["east"])
    # 场长看到的申请里只有遮掩后的手机号
    listed = data(sm.get(s.path("/join-requests")))["items"]
    assert listed and all("contact_phone" not in row and row["phone_masked"] for row in listed)
