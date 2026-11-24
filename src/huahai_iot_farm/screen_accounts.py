"""办公室大屏幕账号（第六期 Task 2，迁移 022）：电脑后台“人员 · 大屏幕”标签用的四个接口。

大屏幕账号不是人：没有手机号，不在 farm.business_users，不出现在人员名单里。它是一个只能进大屏的电脑登录账号，
账号和密码由建的人设，照常用 /auth/login 登录。谁能管、能选哪些基地都在迁移 022 的数据库函数里判定
（操作人只来自会话 farm.actor()）；这里只做输入格式检查、算密码摘要、拼基地名称。
"""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from fastapi import Request
from psycopg.errors import RaiseException
from pydantic import Field

from . import member_authority as gate
from . import models as m
from .repository import fail

ORG_PATH = "/organizations/{organization_id}"
LOGIN_NAME = re.compile(r"^[a-z0-9_]{4,32}$")
RESERVED_PREFIXES = ("sms_", "released_")
PASSWORD_MIN, PASSWORD_MAX = 8, 1024

LOGIN_NAME_INVALID = (
    "LOGIN_NAME_INVALID",
    "登录账号只能用小写字母、数字和下划线，4 到 32 位，不能以 sms_ 或 released_ 开头",
    422,
)
SQL_ERRORS = {
    "SCOPE_FORBIDDEN": gate.NOT_MANAGER,
    "SCOPE_OUTSIDE_STATION": gate.SCOPE_OUTSIDE,
    "SCOPE_REQUIRED": ("SCOPE_REQUIRED", "请选择能看的基地", 422),
    "STATION_NOT_FOUND": ("VALIDATION_FAILED", "所选基地不存在或不属于本公司", 422),
    "LOGIN_NAME_INVALID": LOGIN_NAME_INVALID,
    "LOGIN_NAME_TAKEN": ("LOGIN_NAME_TAKEN", "这个登录账号已被使用，请换一个", 409),
    "VALIDATION_FAILED": ("VALIDATION_FAILED", "请填写正确的名称和密码", 422),
    "RESOURCE_NOT_FOUND": ("RESOURCE_NOT_FOUND", "资源不存在或当前不可访问", 404),
    "VIEWER_ROLE_MISSING": ("SCREEN_ACCOUNT_UNAVAILABLE", "暂时不能建大屏幕账号，请联系平台处理", 503),
    "SCREEN_ACCOUNT_ROLE_DRIFT": (
        "SCREEN_ACCOUNT_ROLE_DRIFT",
        "这个大屏幕账号被加了别的权限，请联系平台处理",
        409,
    ),
}


class ScopeIn(m.Input):
    mode: Literal["ALL_COMPANY", "STATIONS"]
    station_ids: list[UUID] = Field(default_factory=list, max_length=200)


class Create(m.Input):
    model_config = {**m.Input.model_config, "str_strip_whitespace": False}  # 密码原样，不去首尾空格
    name: str = Field(min_length=1, max_length=32)
    login_name: str = Field(max_length=64)
    password: str = Field(max_length=PASSWORD_MAX)
    scope: ScopeIn


class Patch(m.Input):  # 名称去首尾空格（Input 默认）
    name: str | None = Field(default=None, min_length=1, max_length=32)
    scope: ScopeIn | None = None
    status: Literal["ACTIVE", "SUSPENDED"] | None = None


class PasswordReset(m.Input):
    model_config = {**m.Input.model_config, "str_strip_whitespace": False}
    password: str = Field(max_length=PASSWORD_MAX)


def password_hash(password):
    from huahai_iot_admin.security import hash_admin_password

    if len(password) < PASSWORD_MIN:
        fail("PASSWORD_TOO_SHORT", "密码至少 8 位", 422)
    if any(character.isspace() for character in password):
        fail("PASSWORD_POLICY", "密码不能包含空格", 422)
    return hash_admin_password(password)


def sql(tx, query, params=()):
    try:
        return tx.one(query, params)["v"]
    except RaiseException as error:
        code = str(error).split("HUAI_REASON:", 1)[-1].split(":", 1)[0].splitlines()[0].strip()
        if code not in SQL_ERRORS:
            raise
        fail(*SQL_ERRORS[code])


def view(tx, row):
    """数据库返回的一行 → 接口格式（范围带基地名称）。"""
    stations = gate.company_stations(tx)
    if row["scope_mode"] == "ALL_COMPANY":
        scope = {"mode": "ALL_COMPANY", "station_ids": [], "label": "全公司"}
    else:
        ids = sorted(str(value) for value in row["station_ids"])
        names = sorted(stations.get(value, "已删除的基地") for value in ids)
        scope = {"mode": "STATIONS", "station_ids": ids, "label": "、".join(names)}
    return {
        "screen_account_id": row["screen_account_id"],
        "name": row["name"],
        "login_name": row["login_name"],
        "scope": scope,
        "status": row["status"],
        "last_login_at": row["last_login_at"],
        # 数据库只返回当前人能管的账号（场长只看到范围全在本基地的）
        "can_manage": True,
    }


def scope_args(scope):
    if scope is None:
        return None, None
    return scope.mode, [str(value) for value in scope.station_ids] if scope.mode == "STATIONS" else []


def require_writer(tx):
    """写之前先拦：没有管人权限、或不是公司超管 / 场长，就不算密码摘要（Argon2 较慢）。
    并发冲突由仓库的事务重试处理（三次仍冲突返回 503 RETRYABLE_UNAVAILABLE）。"""
    tx.require("members.update")
    if tx.one("SELECT kind FROM farm.screen_account_authority()")["kind"] == "NONE":
        fail(*gate.NOT_MANAGER)


def list_accounts(tx):
    return {"items": [view(tx, row) for row in sql(tx, "SELECT farm.screen_accounts_list() AS v")["items"]]}


def create(tx, body):
    require_writer(tx)
    hashed = password_hash(body.password)
    mode, stations = scope_args(body.scope)
    row = sql(
        tx,
        "SELECT farm.screen_account_create(%s,%s,%s,%s,%s::uuid[]) AS v",
        (body.name.strip(), body.login_name, hashed, mode, stations),
    )
    return view(tx, row)


def update(tx, account_id, body):
    require_writer(tx)
    mode, stations = scope_args(body.scope)
    row = sql(
        tx,
        "SELECT farm.screen_account_update(%s,%s,%s,%s::uuid[],%s) AS v",
        (account_id, body.name, mode, stations, body.status),
    )
    return view(tx, row)


def reset_password(tx, account_id, password):
    require_writer(tx)
    hashed = password_hash(password)
    row = sql(tx, "SELECT farm.screen_account_set_password(%s,%s) AS v", (account_id, hashed))
    return view(tx, row)


def install(router, run):
    @router.get(ORG_PATH + "/screen-accounts")
    def screen_accounts(request: Request, organization_id: UUID):
        return run(request, organization_id, list_accounts)

    @router.post(ORG_PATH + "/screen-accounts")
    def screen_account_create(request: Request, organization_id: UUID, body: Create):
        if not LOGIN_NAME.fullmatch(body.login_name) or body.login_name.startswith(RESERVED_PREFIXES):
            fail(*LOGIN_NAME_INVALID)
        return run(request, organization_id, lambda tx: create(tx, body), True, 201)

    @router.patch(ORG_PATH + "/screen-accounts/{screen_account_id}")
    def screen_account_patch(request: Request, organization_id: UUID, screen_account_id: UUID, body: Patch):
        return run(request, organization_id, lambda tx: update(tx, screen_account_id, body), True)

    @router.post(ORG_PATH + "/screen-accounts/{screen_account_id}/password")
    def screen_account_password(
        request: Request, organization_id: UUID, screen_account_id: UUID, body: PasswordReset
    ):
        return run(
            request, organization_id, lambda tx: reset_password(tx, screen_account_id, body.password), True
        )
