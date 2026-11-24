"""小程序“确认登录电脑后台”：扫到 / 确认 / 取消电脑上的扫码挑战（迁移 017 的 farm.qr_login_*）。

只认小程序会话（Bearer）；当前人须手机号已验证、至少一家在用公司。挑战状态的判定与变化都在数据库函数里
行锁下完成，这里只把结果翻译成接口错误。电脑账号与会话由电脑轮询时签发（huahai_iot_admin.qr_login）。
"""

from __future__ import annotations

import re

from fastapi import Request

from .repository import fail

ERRORS = {
    "QR_UNAVAILABLE": ("QR_UNAVAILABLE", "二维码已失效，请在电脑上刷新", 409),
    "QR_NOT_ALLOWED": ("QR_NOT_ALLOWED", "请先在小程序里加入公司", 403),
}
_CODE = re.compile(r"[A-Za-z0-9]{8}")


def _call(tx, function, code):
    # 函数名来自本模块固定集合，不来自请求
    return tx.one(f"SELECT farm.{function}(%s) AS value", (code.upper(),))["value"]


def install(router, service, result):
    def operate(request, code, function):
        if not _CODE.fullmatch(code or ""):
            fail(*ERRORS["QR_UNAVAILABLE"])
        actor = service.context(request, None, True)
        if not actor.get("session_id"):
            # 电脑后台会话不能替小程序确认登录
            fail("AUTH_REQUIRED", "请在小程序里操作", 401)
        value = service.run(actor, None, lambda tx: _call(tx, function, code))
        if value.get("error"):
            fail(*ERRORS.get(value["error"], ERRORS["QR_UNAVAILABLE"]))
        return result(request, value)

    @router.post("/me/qr-login/{code}/scan")
    def qr_scan(request: Request, code: str):
        return operate(request, code, "qr_login_scan")

    @router.post("/me/qr-login/{code}/confirm")
    def qr_confirm(request: Request, code: str):
        return operate(request, code, "qr_login_confirm")

    @router.post("/me/qr-login/{code}/cancel")
    def qr_cancel(request: Request, code: str):
        return operate(request, code, "qr_login_cancel")
