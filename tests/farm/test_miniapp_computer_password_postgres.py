"""小程序“我的账号”设置电脑登录密码（迁移 020 farm.set_my_computer_password）。只测主流程与安全：
还没有电脑账号的人设密码后能用“手机号 + 密码”在电脑登录（登录记录方式为 PASSWORD），再设一次会退出电脑会话；
少于 8 位 422；没有在用公司的人 403。复用 tests/admin/test_login_records_postgres.py 的应用与造人工具。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "admin"))

from test_login_records_postgres import (  # noqa: E402
    ADMIN,
    FARM,
    apps,  # noqa: F401  （模块级 fixture）
    browser,
    logins,
    miniapp,
    person,
    pytestmark,  # noqa: F401  （未起测试库时跳过）
)


def password_login(pc, phone, password):
    body = {"login_name": phone.removeprefix("+86"), "password": password}
    return pc.post(ADMIN + "/auth/login", json=body)


def test_set_password_on_miniapp_then_sign_in_on_computer(apps):  # noqa: F811
    user_id, phone = person()
    mini = miniapp(apps, user_id)
    short = mini.post(FARM + "/me/password", json={"password": "1234567"})
    assert short.status_code == 422 and short.json()["error"]["reason_code"] == "PASSWORD_TOO_SHORT"

    response = mini.post(FARM + "/me/password", json={"password": "farm-pass-0001"})
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"ok": True}
    with browser(apps, "10.6.0.1") as pc:
        login = password_login(pc, phone, "farm-pass-0001")
        assert login.status_code == 200, login.text
        assert login.json()["data"]["status"] == "AUTHENTICATED"
        assert logins(pc)[0]["method"] == "PASSWORD"
        # 再设一次：与电脑上改密码一致，这个人的电脑会话全部退出；旧密码不能再用
        assert mini.post(FARM + "/me/password", json={"password": "farm-pass-0002"}).status_code == 200
        assert pc.get(ADMIN + "/me").status_code == 401
        assert password_login(pc, phone, "farm-pass-0001").status_code == 401
        assert password_login(pc, phone, "farm-pass-0002").status_code == 200
    assert mini.get(FARM + "/me").status_code == 200  # 小程序会话不受影响


def test_person_without_active_company_cannot_set_password(apps):  # noqa: F811
    user_id, _ = person(member=False)
    response = miniapp(apps, user_id).post(FARM + "/me/password", json={"password": "farm-pass-0001"})
    assert response.status_code == 403
    assert response.json()["error"]["reason_code"] == "PASSWORD_NOT_ALLOWED"
