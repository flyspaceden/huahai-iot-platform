"""小程序“我的账号”：电脑登录记录、退出其他电脑、设置电脑登录密码（迁移 020 的 farm.* 函数）。

只认小程序会话（Bearer），当前人只来自会话（farm.actor()），从不来自请求体。电脑账号经
business_users.linked_admin_user_id 找到，且须是成员影子账号；判定与写入都在数据库函数里完成。
"""

from __future__ import annotations

from fastapi import Request
from pydantic import Field

from . import models as m
from .repository import fail

PASSWORD_MIN, PASSWORD_MAX = 8, 1024
ERRORS = {
    "PASSWORD_NOT_ALLOWED": ("PASSWORD_NOT_ALLOWED", "请先验证手机号并加入公司", 403),
    "PHONE_HASH_REQUIRED": ("PASSWORD_UNAVAILABLE", "暂时不能设置登录密码，请稍后重试", 503),
}


class PasswordSet(m.Input):
    model_config = {**m.Input.model_config, "str_strip_whitespace": False}  # 密码原样，不去首尾空格
    password: str = Field(max_length=PASSWORD_MAX)


def alert_count(tx):
    """GET /me 的 login_alert_count：没看过的新电脑登录条数。"""
    return tx.one("SELECT farm.my_login_alert_count() AS n", ())["n"]


def install(router, service, result):
    def miniapp_actor(request, write):
        actor = service.context(request, None, write)
        if not actor.get("session_id"):
            # 电脑后台会话不能替小程序看登录记录、退出电脑或设密码
            fail("AUTH_REQUIRED", "请在小程序里操作", 401)
        return actor

    @router.get("/me/logins")
    def my_logins(request: Request):
        actor = miniapp_actor(request, True)  # 读的同时把提醒清零
        value = service.run(actor, None, lambda tx: tx.one("SELECT farm.my_login_records() AS v", ())["v"])
        return result(request, {"items": value.get("items", [])})

    @router.post("/me/computers/sign-out")
    def sign_out_computers(request: Request):
        actor = miniapp_actor(request, True)
        revoked = service.run(
            actor, None, lambda tx: tx.one("SELECT farm.sign_out_my_computers() AS n", ())["n"]
        )
        return result(request, {"revoked": int(revoked or 0)})

    @router.post("/me/password")
    def set_password(request: Request, body: PasswordSet):
        from huahai_iot_admin.phone_auth import PhoneAuthError, hmac_phone_hash
        from huahai_iot_admin.security import hash_admin_password

        actor = miniapp_actor(request, True)
        password = body.password
        if len(password) < PASSWORD_MIN:
            fail("PASSWORD_TOO_SHORT", "登录密码至少 8 位", 422)
        if any(character.isspace() for character in password):
            fail("PASSWORD_POLICY", "登录密码不能包含空格", 422)
        binding = service.phone_binding
        new_hash = hash_admin_password(password)

        def apply(tx):
            row = tx.one(
                "SELECT phone FROM farm.business_users WHERE user_id=%s AND phone_verified_at IS NOT NULL",
                (tx.actor,),
            )
            phone_hash = None
            if row and row["phone"] and binding is not None:
                try:
                    phone_hash = hmac_phone_hash(binding.secret, row["phone"])
                except PhoneAuthError:
                    phone_hash = None
            return tx.one("SELECT farm.set_my_computer_password(%s,%s) AS v", (phone_hash, new_hash))["v"]

        value = service.run(actor, None, apply)
        if value.get("error"):
            fail(*ERRORS.get(value["error"], ERRORS["PASSWORD_NOT_ALLOWED"]))
        return result(request, {"ok": True})
