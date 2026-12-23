"""PostgreSQL 是唯一业务事实源；每次命令含回执在同个可重试事务。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import wraps
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import models as m


class FarmError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def fail(code="RESOURCE_NOT_FOUND", message="资源不存在或当前不可访问", status=404):
    raise FarmError(code, message, status)


def authorize_command_receipt(tx, route, response):
    if route.startswith("member-configuration:"):
        tx.require("members.update")
    if route.startswith("decide:"):
        tx.require("members.join_review")
    if route == "quality-reports" or route.startswith(("lab-document", "report-standard:")):
        from .quality_reports import authorize_receipt

        authorize_receipt(tx, route, response)
    if route == "inventory/documents" and "inventory.read" not in tx.permissions():
        from .warehouse import authorize_return_receipt

        authorize_return_receipt(tx, response)
    if route.startswith("alert-rule-import-"):
        tx.membership()
        if not tx.permissions() & {"iot.alert_imports.read", "iot.alert_imports.edit"}:
            tx.require("iot.alert_imports.read")
    if route == "alert-simulation-create":
        if not tx.is_company_permission_owner() and not tx.permissions() & {
            "iot.alert_simulations.read",
            "iot.alert_simulations.run",
        }:
            tx.require("iot.alert_simulations.read")
        for identity in set(response.get("unit_ids") or []) | set(
            (response.get("definition") or {}).get("unit_ids") or []
        ):
            tx.resource("unit", identity)
    actions = {
        "alert-rule-create": "iot.alert_rules.edit",
        "alert-rule-import-create-draft:": "iot.alert_rules.edit",
        "alert-rule-save:": "iot.alert_rules.edit",
        "alert-rule-activate:": "iot.alert_rules.activate",
        "alert-rule-disable:": "iot.alert_rules.activate",
        "alert-baseline-candidate": "iot.alert_baselines.edit",
        "alert-baseline-confirm:": "iot.alert_baselines.confirm",
        "alert-weather-source:": "iot.weather.configure",
        "alert-weather-refresh:": "iot.weather.configure",
        "species-alert-standards": "iot.alerts.standard_configure",
        "alert-point-profile:": "iot.alert_points.configure",
        "lab-external-settings": "lab.external_configure",
        "alert-defaults": "iot.alerts.configure",
        "alert-items:": "iot.alerts.configure",
        "alert-recipients:": "iot.alerts.configure",
        "alert-claim:": "iot.alerts.handle",
        "alert-handle:": "iot.alerts.handle",
        "alert-note:": "iot.alerts.handle",
    }
    action = next((code for prefix, code in actions.items() if route.startswith(prefix)), None)
    if action:
        if not tx.is_company_permission_owner():
            tx.require(action)
        for key in ("draft_definition", "active_definition"):
            for unit_id in (response.get(key) or {}).get("unit_ids", []):
                tx.resource("unit", unit_id)
        if route.startswith(("alert-items:", "alert-recipients:")) and response.get("unit_id"):
            tx.resource("unit", response["unit_id"])
        if route.startswith(("alert-claim:", "alert-handle:", "alert-note:")):
            if response.get("unit_id"):
                tx.resource("unit", response["unit_id"])
            elif getattr(tx, "iam_stations", None) is not None or not (
                tx.is_company_permission_owner() or tx.membership()["scope_mode"] == "ALL_COMPANY"
            ):
                # 没有所属塘的预警只有全公司范围的人能看，回放时同样核验。
                fail()
        if route.startswith("alert-baseline-") and response.get("unit_id"):
            tx.resource("unit", response["unit_id"])
        if route.startswith("alert-point-profile:") and response.get("unit_id"):
            tx.resource("unit", response["unit_id"])
            from .point_profiles import public_change

            if isinstance(response.get("change"), dict):
                response["change"] = public_change(response["change"])
        if route.startswith(("alert-weather-source:", "alert-weather-refresh:")) and response.get(
            "station_id"
        ):
            tx.resource("station", response["station_id"])
    return action


def serializable(value):
    if isinstance(value, dict):
        return {k: serializable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [serializable(v) for v in value]
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, (datetime,)) or hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def digest(value):
    return hashlib.sha256(
        json.dumps(serializable(value), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def items(rows):
    total = getattr(rows, "total", None)
    return {
        "items": list(rows),
        "next_cursor": getattr(rows, "next_cursor", None),
        "has_more": getattr(rows, "has_more", False),
        # 只有按页码取的列表才有总数，见 Tx.listing
        **({} if total is None else {"total": total}),
    }


def numbered(tx):
    """请求带 offset（要按页码取）时给 (每页几条, 从第几条起)，否则 None。"""
    pagination = getattr(tx, "pagination", None)
    if not pagination or "offset" not in pagination[3]:
        return None
    offset = str(pagination[3]["offset"])
    if pagination[1] or not re.fullmatch(r"[0-9]{1,7}", offset):
        fail("VALIDATION_FAILED", "页码无效", 422)
    return tx._page_limit(pagination[2]), int(offset)


def narrow(*conditions):
    """列表筛选：每条是 (SQL 片段, 值…)，请求里没给（值为 None）的整条不要。
    返回 (接在 WHERE 后面的 SQL, 参数)。"""
    used = [(sql, values) for sql, *values in conditions if values[0] is not None]
    return "".join(f" AND {sql}" for sql, _ in used), [value for _, values in used for value in values]


def by_number(column):
    """名称、编号列按里面的数字大小排，“2号塘”在“10号塘”前面：每段数字都补零到 12 位再比。给 listing 的 sorts 用。"""
    padded = rf"regexp_replace(q.{column},'([0-9]+)','000000000000\1','g')"
    return rf"regexp_replace({padded},'0*([0-9]{{12}})(?![0-9])','\1','g')"


def like(text, times=1):
    """搜索词变成 ILIKE 的样式（% 和 _ 按原字算），重复 times 次；没填就全是 None。"""
    text = (text or "").strip()
    if len(text) > 64:
        fail("VALIDATION_FAILED", "搜索内容太长，请缩短", 422)
    return [("%" + re.sub(r"([\\%_])", r"\\\1", text) + "%") if text else None] * times


def day_range(column, date_from, date_to):
    """起止日期（含两头）两条筛选，给 narrow 用。"""
    if date_from and date_to and date_from > date_to:
        fail("VALIDATION_FAILED", "开始日期不能晚于结束日期", 422)
    return (f"{column}>=%s", date_from), (f"{column}<=%s", date_to)


def effective_photo(row):
    original = {
        k: row.get(k)
        for k in ["capture_at", "time_source", "latitude", "longitude", "coordinate_system", "accuracy_m"]
    }
    row["original_capture_metadata"] = original
    row["capture_at"] = row["effective_capture_at"]
    row["time_source"] = row["time_basis"]
    if row.get("location_override"):
        row.update(row["location_override"])
    return row


def others_edit_codes(record_kind, action):
    """改别人的记录要的码（按记录类与动作；范围另由 tx.resource 核验）：
    照片看 photos.*，其他记录看 records.*。
    action 为 "correct" / "void"；不知道具体动作时（True）任一即可，调用方另要求本次动作的码。"""
    family = "photos" if record_kind == "PHOTO" else "records"
    actions = (action,) if action in {"correct", "void"} else ("correct", "void")
    return {f"{family}.{name}" for name in actions}


def receipt_edit_action(route):
    """回执重放时由路由键推出原动作（更正 / 撤销），推不出时为 True。"""
    if route.startswith(("correct:", "photo-correct:")):
        return "correct"
    if route.startswith("void:"):
        return "void"
    return True


def can_review_records(tx):
    # 每日确认 / 事后复核只看“每日确认”权限（records.review），不再要求是公司指定的复核负责人。
    return "records.review" in tx.permissions()


def base_units(operation):
    """设备和基地页的读写：整个操作都能看到基地自身单元，见 Tx.with_base_units。"""

    @wraps(operation)
    def opened(tx, *args, **kwargs):
        return tx.with_base_units(lambda tx: operation(tx, *args, **kwargs))

    return opened


class Tx:
    def __init__(self, connection, actor=None, organization_id=None):
        self.connection, self.actor, self.org = connection, actor, organization_id
        self.member = None
        # 办公室大屏幕账号（不是人、没有业务身份）的只读事务：库按当前电脑会话推出的基地范围；其他事务为 None
        self.screen_stations = None
        # 大屏读取事务（后台大屏塘口 / 预警接口）：“只看大屏”在这里多看读数、预警、设备（见 permission_items）
        self.screen_surface = False
        # 保险查看替身（insurer_access.view）：本次允许读的单元与只读权限码，由 run(insurer_view=…) 赋值；
        # 不是 None 时成员关系、负责人、权限、范围全部按替身算，不读任何成员关系行
        self.insurer_units: list[str] | None = None
        self.insurer_codes: frozenset[str] = frozenset()
        self.base_units = False  # 见 with_base_units

    def one(self, sql, params=()):
        return self.connection.execute(sql, params).fetchone()

    def all(self, sql, params=()):
        return self.connection.execute(sql, params).fetchall()

    def listing(self, sql, params=(), *, id_key, sorts, default, time_key=None):
        """给人翻的列表：请求带 offset 就按页码取，附总数，可换排序；不带的照旧走游标（page），
        老页面和旧版小程序不受影响。
        sorts：{请求里的名字: 查询结果的列名，或 by_number(列名)}；default 和请求的 sort 前面加 - 是倒序。
        空值不论正反都排最后；同值再按 id_key 排，翻页不重不漏。"""
        window = numbered(self)
        if window is None:
            return self.page(sql, params, id_key=id_key, time_key=time_key)
        if self.org:
            self.membership()
        limit, offset = window
        sort = self.pagination[3].get("sort") or default
        column, direction = sorts.get(sort.removeprefix("-")), "DESC" if sort.startswith("-") else "ASC"
        if column is None:
            fail("VALIDATION_FAILED", "排序方式无效", 422)
        query = re.sub(r"\s+LIMIT\s+200\s*$", "", sql.strip(), flags=re.I)
        total = self.one(f"SELECT count(*) AS n FROM ({query}) q", params)["n"]
        key = column if "(" in column else f"q.{column}"
        rows = self.all(
            f"SELECT * FROM ({query}) q ORDER BY {key} {direction} NULLS LAST,q.{id_key} {direction}"
            " LIMIT %s OFFSET %s",
            [*params, limit, offset],
        )
        return PageRows(rows, None, offset + len(rows) < total, total)

    def page(self, sql, params=(), *, id_key=None, time_key=None):
        pagination = getattr(self, "pagination", None)
        if pagination is None:
            return self.all(sql, params)
        query = re.sub(r"\s+LIMIT\s+200\s*$", "", sql.strip(), flags=re.I)
        columns = [
            c.name for c in self.execute("SELECT * FROM (" + query + ") q LIMIT 0", params).description
        ]
        if id_key is not None and id_key not in columns:
            fail("VALIDATION_FAILED", "目录分页主键不在允许字段中", 422)
        id_key = id_key or next(
            (
                name
                for name in [
                    "entry_id",
                    "assignment_id",
                    "membership_id",
                    "job_id",
                    "request_id",
                    "allocation_id",
                    "line_id",
                    "revision_id",
                    "record_id",
                    "photo_id",
                    "batch_id",
                    "scope_id",
                    "unit_id",
                    "group_id",
                    "warehouse_id",
                    "lot_id",
                    "product_id",
                    "species_id",
                    "template_id",
                    "station_id",
                    "organization_id",
                ]
                if name in columns
            ),
            None,
        )
        if id_key is None:
            return self.all(sql, params)
        time_key = time_key or next(
            (
                name
                for name in ["occurred_at", "created_at", "received_at", "start_date", "joined_at"]
                if name in columns
            ),
            None,
        )
        keys = ([(time_key, "date" if time_key == "start_date" else "timestamptz")] if time_key else []) + [
            (id_key, "bigint" if id_key == "version" else "uuid")
        ]
        if id_key == "warehouse_id" and "lot_id" in columns:
            keys.append(("lot_id", "uuid"))
        if id_key in {"template_id", "candidate_id"} and "version" in columns:
            keys.append(("version", "bigint"))
        last_order = list(re.finditer(r"\bORDER\s+BY\b", query, flags=re.I))
        descending = bool(last_order and re.search(r"\bDESC\b", query[last_order[-1].end() :], flags=re.I))
        key, limit, binding, after = self.pagination_state(query, params)
        expressions = [
            f"coalesce(q.{name},'-infinity'::{kind})" if kind in {"date", "timestamptz"} else f"q.{name}"
            for name, kind in keys
        ]
        order = ",".join(expression + (" DESC" if descending else " ASC") for expression in expressions)
        where = ""
        bindings = list(params)
        if after:
            values = after.get("values")
            if not isinstance(values, list) or len(values) != len(keys):
                fail("CURSOR_INVALID", "游标格式已变化，请刷新", 409)
            placeholders = ",".join("%s::" + kind for name, kind in keys)
            where = (
                " WHERE ("
                + ",".join(expressions)
                + ")"
                + ("<" if descending else ">")
                + "("
                + placeholders
                + ")"
            )
            bindings.extend(values)
        rows = self.all(
            "SELECT * FROM (" + query + ") q" + where + " ORDER BY " + order + " LIMIT %s",
            [*bindings, limit + 1],
        )
        return self.finish_page(rows, keys, key, limit, binding)

    def _page_limit(self, requested):
        try:
            limit = int(requested or 50)
        except (ValueError, TypeError):
            fail("VALIDATION_FAILED", "分页大小无效", 422)
        if not 1 <= limit <= 200:
            fail("VALIDATION_FAILED", "分页大小必须在1至200之间", 422)
        return limit

    def pagination_state(self, query, params=()):
        key, raw_cursor, requested_limit, filters = self.pagination
        limit = self._page_limit(requested_limit)
        scopes = (
            sorted(self.insurer_units)
            if getattr(self, "insurer_units", None) is not None
            else self.all(
                """SELECT scope_id,valid_from,valid_until FROM farm.member_scopes WHERE organization_id=%s AND
membership_id=%s AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now()) ORDER
BY scope_id""",
                (self.org, self.membership()["membership_id"]),
            )
            if self.org
            else []
        )
        version = (
            self.membership()["version"]
            if self.org
            else self.one("SELECT version FROM farm.business_users WHERE user_id=%s", (self.actor,))[
                "version"
            ]
        )
        binding = digest(
            {
                "actor": self.actor,
                "org": self.org,
                "sql": query,
                "params": params,
                "filters": filters,
                "version": version,
                "scopes": scopes,
                "iam_stations": getattr(self, "iam_stations", None),
            }
        )
        after = None
        if raw_cursor:
            try:
                encoded, signature = raw_cursor.split(".")
                if not hmac.compare_digest(
                    hmac.new(key, encoded.encode(), hashlib.sha256).hexdigest(), signature
                ):
                    raise ValueError()
                after = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
                if after["binding"] != binding:
                    raise ValueError()
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                fail("CURSOR_INVALID", "游标已失效，请重新读取授权快照", 409)
        return key, limit, binding, after

    def finish_page(self, rows, keys, key, limit, binding):
        has_more = len(rows) > limit
        rows = rows[:limit]
        cursor = None
        if has_more:
            last = rows[-1]
            state = {
                "binding": binding,
                "values": [
                    serializable(last[name]) if last[name] is not None else "-infinity" for name, kind in keys
                ],
            }
            encoded = (
                base64.urlsafe_b64encode(json.dumps(state, separators=(",", ":")).encode())
                .decode()
                .rstrip("=")
            )
            cursor = encoded + "." + hmac.new(key, encoded.encode(), hashlib.sha256).hexdigest()
        return PageRows(rows, cursor, has_more)

    def rpc_page(self, sql, params=()):
        key, limit, binding, after = self.pagination_state(sql, params)
        values = after.get("values") if after else [None, None]
        if not isinstance(values, list) or len(values) != 2:
            fail("CURSOR_INVALID", "游标格式已变化，请刷新", 409)
        rows = self.all(sql, [*params, *values, limit])
        return self.finish_page(
            rows, [("history_at", "timestamptz"), ("history_id", "text")], key, limit, binding
        )

    def execute(self, sql, params=()):
        return self.connection.execute(sql, params)

    def insert(self, table, values):
        # table和列仅由服务端固定调用点提供，客户端不能指定数据库标识符。
        columns = list(values)
        query = psycopg.sql.SQL("INSERT INTO farm.{} ({}) VALUES ({}) RETURNING *").format(
            psycopg.sql.Identifier(table),
            psycopg.sql.SQL(",").join(map(psycopg.sql.Identifier, columns)),
            psycopg.sql.SQL(",").join(psycopg.sql.Placeholder() for _ in columns),
        )
        return self.one(query, [values[c] for c in columns])

    def membership(self):
        if getattr(self, "insurer_units", None) is not None:
            # 保险查看替身：只是本事务里的标记，不是职责，不取任何成员关系行
            self.member = {
                "membership_id": None,
                "organization_id": self.org,
                "user_id": self.actor,
                "role_code": "INSURER_VIEWER",
                "status": "ACTIVE",
                "scope_mode": "SCOPED",
                "version": 0,
                "is_reviewer": False,
            }
            return self.member
        if self.member is None and self.screen_stations is not None:
            # 大屏幕账号按“只看大屏”职责算（同只看大屏的人），范围是它自己的基地，不取任何成员关系行
            self.member = {
                "membership_id": None,
                "organization_id": self.org,
                "user_id": None,
                "role_code": "SCREEN_VIEWER",
                "status": "ACTIVE",
                "scope_mode": "SCOPED",
                "version": 0,
                "is_reviewer": False,
            }
        if self.member is None:
            self.member = self.one(
                """SELECT m.*, EXISTS(SELECT 1 FROM farm.company_reviewers r
                WHERE r.organization_id=m.organization_id AND r.user_id=m.user_id
                AND r.valid_from<=now() AND (r.valid_until IS NULL OR r.valid_until>now()))
AS is_reviewer
                FROM farm.company_memberships m WHERE m.organization_id=%s AND m.user_id=%s
                AND m.status='ACTIVE'""",
                (self.org, self.actor),
            )
            if not self.member:
                if self.is_company_permission_owner():
                    self.member = {
                        "membership_id": None,
                        "organization_id": self.org,
                        "user_id": self.actor,
                        "role_code": "PERMISSION_OWNER",
                        "status": "ACTIVE",
                        "scope_mode": "ALL_COMPANY",
                        "version": 0,
                        "is_reviewer": False,
                    }
                else:
                    fail("SCOPE_FORBIDDEN", "当前公司成员关系无效", 403)
        return self.member

    def is_company_permission_owner(self):
        # 保险查看替身最先判断：平台超管带着替身预览时也不能当成负责人拿到全公司
        if getattr(self, "insurer_units", None) is not None:
            return False
        if self.screen_stations is not None:
            return False
        if getattr(self, "platform_permission_admin", False) or getattr(self, "platform_super_admin", False):
            return True
        if not hasattr(self, "_company_owner"):
            if self.one("SELECT to_regprocedure('farm.current_actor_is_company_permission_owner()') AS fn")[
                "fn"
            ]:
                self._company_owner = bool(
                    self.one("SELECT farm.current_actor_is_company_permission_owner() AS allowed")["allowed"]
                )
            else:
                self._company_owner = False
        return self._company_owner

    def permissions(self):
        """职责默认 + 个人调整（见 effective_permissions）。
        共享阅读 reports.read / lab.read 由报告域按基地派生。"""
        from .effective_permissions import COMPANY_WIDE_CODES, member_permissions
        from .permission_items import SCREEN_SURFACE_FARM_READS, SCREEN_VIEWER

        if getattr(self, "insurer_units", None) is not None:
            # 保险查看替身：只有本次那一类数据的只读码，不读职责默认、不读个人调整
            self._scope_denied = frozenset()
            return set(self.insurer_codes)
        member = self.membership()
        if self.is_company_permission_owner():
            self._scope_denied = frozenset()
            return set(member_permissions(self, member, {}, is_owner=True))
        overrides = [] if self.screen_stations is not None else self.all(
            "SELECT permission_code,allowed FROM farm.member_permission_overrides WHERE organization_id=%s AND membership_id=%s",
            (self.org, member["membership_id"]),
        )
        # 先按全公司口径算，再扣掉只因范围不是全公司而不生效的码（记下来给 require 说明原因）。
        full = member_permissions(self, member, overrides, is_owner=False, all_company=True)
        allowed = full if member.get("scope_mode") == "ALL_COMPANY" else full - COMPANY_WIDE_CODES
        self._scope_denied = full - allowed
        if self.screen_surface and member.get("role_code") == SCREEN_VIEWER:
            allowed = allowed | SCREEN_SURFACE_FARM_READS
        return set(allowed)

    def require(self, code):
        if code in self.permissions():
            return
        if code in getattr(self, "_scope_denied", ()):
            from .effective_permissions import COMPANY_WIDE_MESSAGE

            fail("SCOPE_FORBIDDEN", COMPANY_WIDE_MESSAGE, 403)
        fail("SCOPE_FORBIDDEN", "当前账号没有这项操作权限，请联系公司超级管理员", 403)

    def admin(self, structure=False):
        self.membership()

    def _member_scope_sql(self, kind, alias):
        # 子查询用专门的别名：和调用方的撞了，条件会变成自己等于自己，有一个整基地范围的人就能看到所有基地
        own = "granted_scope_"
        if alias == own:
            raise ValueError("范围条件的表别名不能是 " + own)
        if getattr(self, "insurer_units", None) is not None:
            # 保险查看替身：只有本次允许的单元（及其所在基地 / 塘组），不含仓库
            units = list(self.insurer_units)
            if kind == "unit":
                return f"{alias}.unit_id=ANY(%s::uuid[])", [units]
            if kind == "station":
                return (
                    f"{alias}.station_id IN (SELECT station_id FROM farm.production_units "
                    "WHERE unit_id=ANY(%s::uuid[]))",
                    [units],
                )
            if kind == "group":
                return (
                    f"{alias}.group_id IN (SELECT group_id FROM farm.production_units "
                    "WHERE unit_id=ANY(%s::uuid[]))",
                    [units],
                )
            return "FALSE", []
        if self.screen_stations is not None:
            return f"{alias}.station_id=ANY((SELECT farm.current_screen_account_stations())::uuid[])", []
        if self.is_company_permission_owner() or self.membership()["scope_mode"] == "ALL_COMPANY":
            return "TRUE", []
        # 每个范围必须尚有效；下级授权不会反向获得整个基地。
        options = [f"{own}.{kind}_id={alias}.{kind}_id"]
        if kind in {"unit", "group", "warehouse"}:
            options.append(f"{own}.station_id={alias}.station_id")
        if kind == "unit":
            # 基地自身单元只给全公司和整个基地的人；它挂在一个分组里，但不归组长管
            options.append(f"{own}.group_id={alias}.group_id" + (
                f" AND {alias}.unit_type<>'STATION'" if self.base_units else ""))
        return (
            f"EXISTS(SELECT 1 FROM farm.member_scopes {own} WHERE {own}.organization_id=%s"
            f" AND {own}.membership_id=%s AND {own}.valid_from<=now()"
            f" AND ({own}.valid_until IS NULL OR {own}.valid_until>now()) AND ("
            + " OR ".join(options)
            + "))",
            [self.org, self.membership()["membership_id"]],
        )

    def with_base_units(self, callback):
        """callback(tx) 里能读到装盒子用的“基地自身”单元（迁移 145 的 STATION）。
        它不是塘也不是地块，别处默认读不到；只有设备和基地页这几条路打开。"""
        if self.base_units:
            return callback(self)
        self.execute("SELECT set_config('farm.base_units','on',true)")
        self.base_units = True
        try:
            result = callback(self)
        except FarmError:
            self._hide_base_units()
            raise
        # 不写 finally：数据库报错后再发一句会盖掉原来的错误，run 的冲突重试就不生效了
        self._hide_base_units()
        return result

    def _hide_base_units(self):
        # 事务已经中止（数据库报错后改抛 FarmError 的）：再发一句会盖掉原来的错误；这个设置退回时自己失效
        if self.connection.info.transaction_status is not psycopg.pq.TransactionStatus.INERROR:
            self.execute("SELECT set_config('farm.base_units','',true)")
        self.base_units = False

    def scope_sql(self, kind, alias):
        business, params = self._member_scope_sql(kind, alias)
        iam = getattr(self, "iam_stations", None)
        if iam is not None:
            return f"({business}) AND {alias}.station_id=ANY(%s::uuid[])", [*params, iam]
        return business, params

    def resource(self, kind, resource_id, lock=False):
        table = {
            "unit": "farm.production_units",
            "group": "farm.management_groups",
            "station": "iot.stations",
            "warehouse": "farm.warehouses",
        }[kind]
        scope, params = self.scope_sql(kind, "r")
        row = self.one(
            f"SELECT r.* FROM {table} r WHERE r.organization_id=%s AND r.{kind}_id=%s AND ({scope})"
            + (" FOR UPDATE" if lock else ""),
            [self.org, resource_id, *params],
        )
        if not row:
            fail()
        iam_stations = getattr(self, "iam_stations", None)
        if iam_stations is not None:
            station = row.get("station_id")
            if station is None or str(station) not in iam_stations:
                fail("SCOPE_FORBIDDEN", "不在当前后台基地授权范围", 403)
        return row

    def cycle(self, cycle_id, lock=False):
        row = self.one(
            "SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND cycle_id=%s"
            + (" FOR UPDATE" if lock else ""),
            (self.org, cycle_id),
        )
        if not row:
            fail()
        self.resource("unit", row["unit_id"])
        return row

    def station_day(self, station_id, when):
        setting = self.one(
            "SELECT business_timezone FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
            (self.org, station_id),
        )
        if not setting:
            fail("DEPENDENCY_NOT_READY", "基地尚未配置业务时区", 409)
        return when.astimezone(ZoneInfo(setting["business_timezone"])).date()

    def command(self, route, payload, callback, identity=False):
        command_id = payload.client_command_id
        binding = {"route": route, "payload": payload.model_dump(mode="json")}
        if route.startswith("join:"):
            # 旧038命令缺少新增资料字段，保持原hash才能重放既有成功回执。
            for field in ("applicant_name", "contact_phone", "station_id"):
                if field not in payload.model_fields_set:
                    binding["payload"].pop(field, None)
        if route.startswith("decide:"):
            for field in ("scope_mode", "scopes", "grants", "expected_member_version", "scope"):
                if field not in payload.model_fields_set:
                    binding["payload"].pop(field, None)
        if route.startswith("member:") and "phone" not in payload.model_fields_set:
            # 第四期给停用 / 恢复加了可选的 phone：不带时保持原hash，旧回执照常重放。
            binding["payload"].pop("phone", None)
        if route.startswith("koi-fish-photo:"):
            # 046 给鱼照片登记加了 media_kind / duration_s：没带时保持原hash，
            # 上线前发出的照片命令照常重放（R11）。只认带冒号的登记路由，作废 / 补体长不受影响。
            for field in ("media_kind", "duration_s"):
                if field not in payload.model_fields_set:
                    binding["payload"].pop(field, None)
        if route == "create:units":
            # 建塘、建地块加了基地和地块资料：没带时保持原hash，旧命令照常重放。
            for field in ("station_id", "crop_code", "soil_texture", "field_capacity_pct"):
                if field not in payload.model_fields_set:
                    binding["payload"].pop(field, None)
        if route.startswith("collection:deploy:") and "target_station_id" not in payload.model_fields_set:
            # 换地方加了“装在基地上”：没带时保持原hash，旧命令照常重放。
            binding["payload"].pop("target_station_id", None)
        if route.startswith("member-configuration:"):
            # 本轮早期候选将未提交的分工参数null计入hash；退役API字段后仍保留原命令回放。
            binding["payload"]["responsibility_unit_ids"] = None
        legacy_hash = digest(binding)
        body_hash = legacy_hash
        if route.startswith("decide:") and payload.decision == "APPROVED":
            # 原回执仍可重放；新批准必须区分沿用预设与明确选择默认职责。
            body_hash = digest({**binding, "role_selected": "role_code" in payload.model_fields_set})
        self.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            (f"farm:{self.org}:{self.actor}:{command_id}",),
        )
        old = self.one(
            """SELECT * FROM farm.command_receipts WHERE actor_id=%s AND client_command_id=%s AND
organization_id IS NOT DISTINCT FROM %s""",
            (self.actor, command_id, None if identity else self.org),
        )
        if old:
            if not identity:
                if route.startswith("review:") and not can_review_records(self):
                    fail("SCOPE_FORBIDDEN", "复核职责已撤销，不能重放该公司复核操作", 403)
                linked = self.all(
                    "SELECT record_id FROM farm.command_records WHERE receipt_id=%s ORDER BY position",
                    (old["receipt_id"],),
                )
                # 饲料核销回执（仓管员）：按“饲料核销”核验并只要求能看这条记录，与首次提交同一口径
                reconcile = route.startswith("correct:") and old["response"].get("feed_reconcile") is True
                if route.startswith("correct:"):
                    # 路由层不再预先要求“更正记录”（核销另有口径），重放在这里按原口径核验
                    self.require("inventory.reconcile" if reconcile else "records.correct")
                action = authorize_command_receipt(self, route, old['response'])
                for record in linked:
                    self.record(
                        record["record_id"],
                        edit=receipt_edit_action(route)
                        if not route.startswith("review:") and action is None and not reconcile
                        else False,
                    )
            if old["payload_hash"] not in {body_hash, legacy_hash}:
                fail("COMMAND_PAYLOAD_CONFLICT", "相同命令编号包含不同内容", 409)
            return {**old["response"], "replayed": True}
        response = callback()
        receipt = uuid4()
        response = {**response, "receipt_id": str(receipt), "replayed": False}
        self.insert(
            "command_receipts",
            {
                "receipt_id": receipt,
                "scope_kind": "IDENTITY" if identity else "COMPANY",
                "organization_id": None if identity else self.org,
                "actor_id": self.actor,
                "client_command_id": command_id,
                "route_key": route,
                "payload_hash": body_hash,
                "response": Jsonb(serializable(response)),
            },
        )
        records = response.get("records", [response] if response.get("record_id") else [])
        for position, record in enumerate(records):
            self.insert(
                "command_records",
                {
                    "receipt_id": receipt,
                    "organization_id": self.org,
                    "record_id": record["record_id"],
                    "position": position,
                },
            )
        return response

    def new_revision(
        self,
        kind,
        when,
        body,
        *,
        record_id=None,
        old=None,
        operation="CREATE",
        reason=None,
        station_id=None,
        no_review=False,
    ):
        record_id = UUID(str(record_id)) if record_id else uuid4()
        if old is None:
            self.insert(
                "business_records",
                {
                    "record_id": record_id,
                    "organization_id": self.org,
                    "record_kind": kind,
                    "original_author_id": self.actor,
                },
            )
        version = old["current_version"] + 1 if old else 1
        requirement = "NONE" if no_review else "EXEMPT" if self.membership()["is_reviewer"] else "REQUIRED"
        revision = self.insert(
            "record_revisions",
            {
                "organization_id": self.org,
                "record_id": record_id,
                "revision_no": version,
                "supersedes_revision_id": old["current_revision_id"] if old else None,
                "operation": operation,
                "occurred_at": when,
                "business_date": self.station_day(station_id, when) if station_id else None,
                "submitted_by": self.actor,
                "reason": reason,
                "payload_hash": digest(body),
                "review_requirement": requirement,
            },
        )
        return record_id, revision

    def finish(self, record_id, revision):
        self.execute(
            """UPDATE farm.business_records SET current_revision_id=%s,current_version=%s WHERE
record_id=%s AND organization_id=%s""",
            (revision["revision_id"], revision["revision_no"], record_id, self.org),
        )
        if revision["supersedes_revision_id"]:
            self.execute(
                """UPDATE farm.record_discrepancies SET
status='RESOLVED',resolved_by=%s,resolution_revision_id=%s WHERE organization_id=%s AND
record_id=%s AND revision_id<>%s AND status='OPEN'""",
                (self.actor, revision["revision_id"], self.org, record_id, revision["revision_id"]),
            )
        differences = self.all(
            "SELECT * FROM farm.record_discrepancies WHERE organization_id=%s AND revision_id=%s",
            (self.org, revision["revision_id"]),
        )
        return {
            "record_id": record_id,
            "revision": revision["revision_no"],
            "revision_id": revision["revision_id"],
            "effect_status": "VOIDED" if revision["operation"] == "VOID" else "POSTED",
            "review_status": {"REQUIRED": "PENDING", "EXEMPT": "EXEMPT", "NONE": "NONE"}[
                revision["review_requirement"]
            ],
            "discrepancies": differences,
        }

    def discrepancy(self, revision, kind, resource_id, code, expected=None, actual=None):
        return self.insert(
            "record_discrepancies",
            {
                "organization_id": self.org,
                "record_id": revision["record_id"],
                "revision_id": revision["revision_id"],
                "resource_kind": kind,
                "resource_id": resource_id,
                "reason_code": code,
                "expected_value": expected,
                "recorded_value": actual,
                "difference": actual - expected if actual is not None and expected is not None else None,
            },
        )

    def balance(self, cycle_id):
        return self.one(
            """WITH totals AS (
            SELECT sum(count_delta) AS count,sum(weight_delta_kg) AS weight_kg
            FROM farm.unit_quantity_entries WHERE organization_id=%s AND cycle_id=%s
        ), missing AS (
            SELECT count(*) FILTER(WHERE l.count_value IS NULL) AS count_missing,
             count(*) FILTER(WHERE l.weight_kg IS NULL) AS weight_missing
            FROM farm.production_event_lines l JOIN farm.record_revisions r
USING(revision_id)
            JOIN farm.business_records b ON b.current_revision_id=r.revision_id
            WHERE l.organization_id=%s AND l.cycle_id=%s AND r.operation<>'VOID' AND
l.direction<>'OBSERVATION'
        ) SELECT CASE WHEN count_missing=0 THEN count END AS count,
            CASE WHEN weight_missing=0 THEN weight_kg END AS weight_kg,
            count AS known_count_delta,weight_kg AS known_weight_delta_kg,
            count_missing=0 AND count IS NOT NULL AS count_is_complete,
            weight_missing=0 AND weight_kg IS NOT NULL AS weight_is_complete
            FROM totals CROSS JOIN missing""",
            (self.org, cycle_id, self.org, cycle_id),
        )

    def visible_record_sql(self, alias="b"):
        us, up = self.scope_sql("unit", "acl_u")
        ws, wp = self.scope_sql("warehouse", "acl_w")
        gs, gp = self.scope_sql("group", "acl_g")
        # 不返回仅部分目标获授权的多资源记录。VOID以原typed事实判断范围。
        production = f"EXISTS(SELECT 1 FROM farm.record_revisions acl_r JOIN farm.production_record_locations acl_l USING(revision_id) WHERE acl_r.record_id={alias}.record_id) AND NOT EXISTS(SELECT 1 FROM farm.record_revisions acl_r JOIN farm.production_record_locations acl_l USING(revision_id) JOIN farm.production_units acl_u ON acl_u.unit_id=acl_l.unit_id WHERE acl_r.record_id={alias}.record_id AND NOT coalesce(({us}),false))"
        inventory = f"EXISTS(SELECT 1 FROM farm.inventory_line_keys acl_k WHERE acl_k.record_id={alias}.record_id) AND NOT EXISTS(SELECT 1 FROM farm.inventory_line_keys acl_k JOIN farm.inventory_line_versions acl_l USING(line_id) JOIN farm.warehouses acl_w ON acl_w.warehouse_id=acl_l.from_warehouse_id OR acl_w.warehouse_id=acl_l.to_warehouse_id WHERE acl_k.record_id={alias}.record_id AND NOT coalesce(({ws}),false)) AND NOT EXISTS(SELECT 1 FROM farm.inventory_line_keys acl_k JOIN farm.inventory_line_versions acl_l USING(line_id) JOIN farm.production_units acl_u ON acl_u.unit_id=acl_l.recipient_unit_id WHERE acl_k.record_id={alias}.record_id AND NOT coalesce(({us}),false)) AND NOT EXISTS(SELECT 1 FROM farm.inventory_line_keys acl_k JOIN farm.inventory_line_versions acl_l USING(line_id) JOIN farm.management_groups acl_g ON acl_g.group_id=acl_l.recipient_group_id WHERE acl_k.record_id={alias}.record_id AND NOT coalesce(({gs}),false))"
        allocation = f"EXISTS(SELECT 1 FROM farm.material_allocations acl_a WHERE acl_a.allocation_id={alias}.record_id) AND NOT EXISTS(SELECT 1 FROM farm.material_allocations acl_a JOIN farm.production_units acl_u ON acl_u.unit_id=acl_a.to_unit_id WHERE acl_a.allocation_id={alias}.record_id AND NOT coalesce(({us}),false))"
        photo = f"EXISTS(SELECT 1 FROM farm.photo_records acl_p WHERE acl_p.record_id={alias}.record_id AND acl_p.organization_id={alias}.organization_id)"
        clauses, params = [], []
        permissions = self.permissions()
        if "production.read" in permissions:
            clauses.append(production)
            params.extend(up)
        if "inventory.read" in permissions:
            clauses.extend([inventory, allocation])
            params.extend([*wp, *up, *gp, *up])
        if "photos.read" in permissions:
            clauses.append(photo)
        if permissions & {"iot.alert_rules.read", "iot.alert_rules.edit", "iot.alert_rules.activate"}:
            clauses.append(f"""{alias}.record_kind='COMPANY_ALERT_RULE' AND EXISTS(
 SELECT 1 FROM farm.company_alert_rules acl_cr WHERE acl_cr.organization_id={alias}.organization_id
 AND acl_cr.record_id={alias}.record_id AND NOT EXISTS(
 SELECT 1 FROM jsonb_array_elements_text(acl_cr.draft_definition->'unit_ids') id
 JOIN farm.production_units acl_u ON acl_u.unit_id=id::uuid AND acl_u.organization_id=acl_cr.organization_id
 WHERE NOT coalesce(({us}),false)))""")
            params.extend(up)
        if permissions & {"iot.alert_baselines.read", "iot.alert_baselines.edit", "iot.alert_baselines.confirm"}:
            clauses.append(f"""{alias}.record_kind='ALERT_BASELINE' AND EXISTS(
 SELECT 1 FROM farm.alert_baselines acl_bl JOIN farm.production_units acl_u USING(organization_id,unit_id)
 WHERE acl_bl.organization_id={alias}.organization_id AND acl_bl.record_id={alias}.record_id AND ({us}))""")
            params.extend(up)
        if permissions & {"iot.weather.read", "iot.weather.configure"}:
            ss, sp = self.scope_sql("station", "acl_s")
            clauses.append(f"""{alias}.record_kind='ALERT_WEATHER_SOURCE' AND EXISTS(
 SELECT 1 FROM farm.alert_weather_sources acl_src JOIN iot.stations acl_s USING(organization_id,station_id)
 WHERE acl_src.organization_id={alias}.organization_id AND acl_src.record_id={alias}.record_id AND ({ss}))""")
            params.extend(sp)
        if "iot.alerts.standard_configure" in permissions:
            clauses.append(f"{alias}.record_kind='SPECIES_ALERT_STANDARDS'")
        if "iot.alerts.species_configure" in permissions:
            clauses.append(f"""{alias}.record_kind='POND_SPECIES_ALERTS' AND EXISTS(
 SELECT 1 FROM farm.pond_species_alerts acl_ps
 JOIN farm.production_units acl_u ON acl_u.unit_id=acl_ps.unit_id
 WHERE acl_ps.organization_id={alias}.organization_id AND acl_ps.record_id={alias}.record_id AND ({us}))""")
            params.extend(up)
        return " OR ".join("(" + clause + ")" for clause in clauses) or "FALSE", params

    def record(self, record_id, lock=False, edit=False):
        row = self.one(
            """SELECT b.*,r.operation,r.occurred_at,r.review_requirement FROM farm.business_records b JOIN
farm.record_revisions r ON r.revision_id=b.current_revision_id WHERE b.organization_id=%s
AND b.record_id=%s"""
            + (" FOR UPDATE OF b" if lock else ""),
            (self.org, record_id),
        )
        if not row:
            fail()
        from .permissions import business_permission

        if row["record_kind"] in {"COMPANY_ALERT_RULE", "ALERT_BASELINE", "ALERT_WEATHER_SOURCE"}:
            from . import alert_rule_center as arc
            allowed = ({arc.RULE_READ, arc.RULE_EDIT, arc.RULE_ACTIVATE} if row["record_kind"] == "COMPANY_ALERT_RULE"
                       else {"iot.weather.read", "iot.weather.configure"} if row["record_kind"] == "ALERT_WEATHER_SOURCE"
                       else {"iot.alert_baselines.read", "iot.alert_baselines.edit", "iot.alert_baselines.confirm"})
            if not self.is_company_permission_owner() and not self.permissions() & allowed:
                self.require(business_permission(row["record_kind"]))
            if row["record_kind"] == "COMPANY_ALERT_RULE":
                setting = self.one("SELECT * FROM farm.company_alert_rules WHERE organization_id=%s AND record_id=%s", (self.org, record_id))
                if not setting:
                    fail()
                arc._visible(self, setting)
            elif row["record_kind"] == "ALERT_WEATHER_SOURCE":
                setting = self.one("SELECT station_id FROM farm.alert_weather_sources WHERE organization_id=%s AND record_id=%s", (self.org, record_id))
                if not setting:
                    fail()
                self.resource("station", setting["station_id"])
            else:
                setting = self.one("SELECT unit_id FROM farm.alert_baselines WHERE organization_id=%s AND record_id=%s", (self.org, record_id))
                if not setting:
                    fail()
                self.resource("unit", setting["unit_id"])
            if edit and not self.is_company_permission_owner():
                self.require(business_permission(row["record_kind"]))
            return row

        if row["record_kind"] in {"SPECIES_ALERT_STANDARDS", "POND_SPECIES_ALERTS"}:
            self.require(business_permission(row["record_kind"]))
            if row["record_kind"] == "POND_SPECIES_ALERTS":
                resource = self.one("SELECT unit_id FROM farm.pond_species_alerts "
                                    "WHERE organization_id=%s AND record_id=%s",
                                    (self.org, record_id))
                if not resource:
                    fail()
                self.resource("unit", resource["unit_id"])
            return row

        if edit and row["record_kind"] != "PHOTO":
            self.require(business_permission(row["record_kind"]))
        elif row["record_kind"] == "PHOTO":
            self.require("photos.read")
        elif row["record_kind"] in {"PURCHASE", "ISSUE", "RETURN", "WAREHOUSE_TRANSFER", "ALLOCATION"}:
            self.require("inventory.read")
        else:
            self.require("production.read")
        if (
            edit
            and str(row["original_author_id"]) != str(self.actor)
            # 不再有“公司指定复核负责人”：在自己范围内有这一类记录的更正 / 撤销权限即可处理别人的记录
            and not self.permissions() & others_edit_codes(row["record_kind"], edit)
        ):
            fail("SCOPE_FORBIDDEN", "没有更正或撤销他人记录的权限", 403)
        if row["record_kind"] == "PHOTO":
            self.photo(record_id=record_id)
        elif row["record_kind"] == "ALLOCATION":
            allocations = self.all(
                "SELECT DISTINCT to_unit_id FROM farm.material_allocations "
                "WHERE organization_id=%s AND allocation_id=%s",
                (self.org, record_id),
            )
            if not allocations:
                fail()
            for a in allocations:
                self.resource("unit", a["to_unit_id"])
        else:
            if row["record_kind"] == "OBSERVATION":
                # 观察可更正塘；详情/历史也按列表相同的完整历史塘范围核验。
                lines = self.all(
                    """SELECT DISTINCT l.unit_id FROM farm.production_record_locations l
 JOIN farm.record_revisions r USING(revision_id) WHERE r.organization_id=%s AND r.record_id=%s""",
                    (self.org, record_id),
                )
            else:
                lines = self.all(
                    "SELECT DISTINCT unit_id FROM farm.production_record_locations WHERE revision_id=%s",
                    (row["current_revision_id"],),
                )
            if not lines and row["operation"] == "VOID":
                lines = self.all(
                    """SELECT DISTINCT l.unit_id FROM farm.production_record_locations l
JOIN farm.record_revisions r ON r.revision_id=l.revision_id WHERE
r.record_id=%s""",
                    (record_id,),
                )
            for line in lines:
                self.resource("unit", line["unit_id"])
            inventory = self.all(
                "SELECT * FROM farm.inventory_line_versions WHERE revision_id=%s",
                (row["current_revision_id"],),
            )
            if not inventory and row["operation"] == "VOID":
                inventory = self.all(
                    """SELECT l.* FROM farm.inventory_line_versions l JOIN farm.record_revisions r
USING(revision_id) WHERE r.record_id=%s""",
                    (record_id,),
                )
            for line in inventory:
                for key in ("from_warehouse_id", "to_warehouse_id"):
                    if line[key]:
                        self.resource("warehouse", line[key])
                if line["recipient_group_id"]:
                    self.resource("group", line["recipient_group_id"])
                if line["recipient_unit_id"]:
                    self.resource("unit", line["recipient_unit_id"])
        return row

    def record_revision(self, record_id, revision_id):
        """按现有记录入口权限及引用版本的资源范围核验只读追溯。"""
        record = self.record(record_id)
        from .permissions import business_permission

        kind = record["record_kind"]
        if not (business_permission(kind).startswith(("production.", "inventory.")) or kind == "ALLOCATION"):
            fail()
        revision = self.one(
            "SELECT * FROM farm.record_revisions WHERE organization_id=%s AND record_id=%s "
            "AND revision_id=%s AND operation<>'VOID'",
            (self.org, record_id, revision_id),
        )
        if not revision:
            fail()
        different_version = str(record["current_revision_id"]) != str(revision_id)
        if different_version:
            for line in self.all(
                "SELECT DISTINCT unit_id FROM farm.production_record_locations "
                "WHERE organization_id=%s AND revision_id=%s", (self.org, revision_id),
            ):
                self.resource("unit", line["unit_id"])
        if different_version or kind == "RETURN":
            for line in self.all(
                "SELECT * FROM farm.inventory_line_versions WHERE organization_id=%s AND revision_id=%s",
                (self.org, revision_id),
            ):
                for resource, key in (
                    ("warehouse", "from_warehouse_id"), ("warehouse", "to_warehouse_id"),
                    ("group", "recipient_group_id"), ("unit", "recipient_unit_id"),
                ):
                    if line[key]:
                        self.resource(resource, line[key])
                if kind == "RETURN":
                    from .warehouse import source_allocation, source_issue

                    allocation_id = line["return_allocation_id"]
                    source = source_issue(
                        self, line["return_issue_line_id"], line["return_issue_revision_id"], line["lot_id"],
                        check_group_scope=not bool(allocation_id),
                    )
                    self.resource("warehouse", source["from_warehouse_id"])
                    if allocation_id:
                        source_allocation(self, allocation_id, line["return_allocation_revision_id"], source)
        # ALLOCATION 的所有历史目标塘已由 record() 校验。
        return record, revision

    def photo(self, photo_id=None, record_id=None):
        self.require("photos.read")
        row = self.one(
            """SELECT p.*,b.current_version,b.current_revision_id,b.original_author_id,r.operation,
            a.assignment_version,a.state AS assignment_state,a.method,a.unit_id,a.cycle_id,a.station_id,
            a.frozen_group_id,a.group_context_basis,fg.name AS frozen_group_name,
            u.name AS unit_name,ac.state AS cycle_state,a.reason AS assignment_reason,c.category_code,c.note,
            c.effective_capture_at,c.time_basis,c.location_override,s.content_type,s.upload_state,
            fd.time_zone,fd.capture_local_date,fd.date_version,fd.station_id AS capture_date_station_id,
            coalesce(fd.basis,'LEGACY_UNCONFIRMED') AS capture_date_basis
            FROM farm.photo_records p JOIN farm.business_records b ON b.record_id=p.record_id
            JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
            JOIN farm.photo_content_revisions c ON c.revision_id=b.current_revision_id
            JOIN farm.media_assets s ON s.asset_id=p.asset_id
            LEFT JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
            LEFT JOIN farm.production_units u ON u.unit_id=a.unit_id
            LEFT JOIN farm.management_groups fg ON fg.group_id=a.frozen_group_id AND fg.organization_id=p.organization_id
            LEFT JOIN farm.unit_cycles ac ON ac.cycle_id=a.cycle_id
            LEFT JOIN farm.photo_capture_date_revisions fd ON fd.capture_date_id=p.current_capture_date_id
            WHERE p.organization_id=%s AND (p.photo_id=%s OR p.record_id=%s)""",
            (self.org, photo_id, record_id),
        )
        if not row:
            fail()
        from .media import cycle_date_context

        photo = effective_photo(row)
        photo.update(cycle_date_context(self, photo))
        return photo


class PostgresFarmRepository:
    def __init__(self, connect_factory, *, metric_catalog_loader=None):
        self.connect_factory = connect_factory
        self.metric_catalog_loader = metric_catalog_loader

    def runtime_metric_catalog(self):
        from huahai_iot.metric_catalog import legacy_snapshot

        if self.metric_catalog_loader is None:
            return legacy_snapshot()
        with self.connect_factory() as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            return self.metric_catalog_loader(connection)

    def run(
        self,
        actor,
        organization_id,
        operation,
        *,
        token_hash=None,
        admin_id=None,
        iam_stations=None,
        verified_wechat=None,
        platform_permission_admin=False,
        platform_super_admin=False,
        trusted_company_permission_owner=False,
        owner_permission_admin=False,
        read_only=False,
        screen_account=False,
        screen_surface=False,
        history_queue=False,
        insurer_view=None,
    ):
        # 大屏幕账号：没有业务身份，只读；能看的基地由库按电脑会话（farm.admin_id）推出。
        # 唯一例外 history_queue：大屏趋势首次读取时排历史索引的派生任务（系统缓存，不是业务数据）。
        if screen_account and (actor or not admin_id or not organization_id):
            fail("SCOPE_FORBIDDEN", "当前大屏账号尚未关联本公司塘口读取权限", 403)
        # 可写的大屏幕账号事务只给大屏趋势排历史索引的那个闭包（screen_ponds 给它打了标记），别的操作一律只读
        if history_queue and not (screen_account and getattr(operation, "screen_history_queue", False)):
            fail("SCOPE_FORBIDDEN", "大屏幕账号只能读取", 403)
        read_only = read_only or (screen_account and not history_queue)
        # 保险查看替身（insurer_access.view）：一律只读，必须有人、有被看那口塘所属的公司。
        # 可以没有人的只有两种，都必须有电脑会话（admin_id）：平台预览（as_insurer，平台超管），
        # 和保险公司的大屏幕账号（insurer_view.display）。真正认人由库里的 farm.insurer_can_read_unit 做。
        if insurer_view is not None:
            previewing = not actor and admin_id and (
                platform_super_admin or getattr(insurer_view, "display", False) is True
            )
            if (not actor and not previewing) or not organization_id or screen_account or history_queue:
                fail("SCOPE_FORBIDDEN", "保险查看缺少身份或公司", 403)
            read_only = True
        for attempt in range(3):
            try:
                with self.connect_factory() as connection:
                    connection.row_factory = dict_row
                    connection.execute(
                        "SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY" if read_only
                        else "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"
                    )
                    # 网页的查询都很短，数据一多就触发 JIT 编译，反而每条多等半秒到一秒多
                    connection.execute("SET LOCAL jit=off")
                    connection.execute(
                        """SELECT
set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true),set_config('farm.token_hash',%s,true),set_config('farm.admin_id',%s,true),set_config('farm.insurer_id',%s,true)""",
                        (
                            str(actor) if actor else "",
                            str(organization_id) if organization_id else "",
                            token_hash or "",
                            str(admin_id) if admin_id else "",
                            # 没有保险查看时写空串，不沿用连接上的旧值
                            str(insurer_view.insurer_id) if insurer_view is not None else "",
                        ),
                    )
                    if verified_wechat:
                        connection.execute(
                            "SELECT set_config('farm.wechat_appid',%s,true),set_config('farm.wechat_openid',%s,true)",
                            (verified_wechat["appid"], verified_wechat["openid"]),
                        )
                    connection.execute(
                        "SELECT set_config('farm.platform_super_admin',%s,true)",
                        ("true" if platform_super_admin else "false",),
                    )
                    tx = Tx(connection, actor, organization_id)
                    if insurer_view is not None:
                        tx.insurer_units = [str(value) for value in insurer_view.unit_ids]
                        tx.insurer_codes = frozenset(insurer_view.codes)
                        # 本事务内由库再核一次：每个单元此刻都还在授权里（查范围与真正读取之间被收回也读不到）。
                        # drop_stale：去掉已失效的继续（列表类读取），一个都不剩才 404；否则全部仍有效才行。
                        if tx.insurer_units and getattr(insurer_view, "drop_stale", False):
                            tx.insurer_units = [
                                row["unit_id"]
                                for row in tx.all(
                                    "SELECT u::text AS unit_id FROM unnest(%s::uuid[]) WITH ORDINALITY t(u,n) "
                                    "WHERE farm.insurer_can_read_unit(u) ORDER BY n",
                                    (tx.insurer_units,),
                                )
                            ]
                            if not tx.insurer_units:
                                fail()
                        elif not tx.insurer_units or not tx.one(
                            "SELECT bool_and(farm.insurer_can_read_unit(u)) AS ok FROM unnest(%s::uuid[]) u",
                            (tx.insurer_units,),
                        )["ok"]:
                            fail()
                    from .task_scopes import current_scope

                    task_scope = current_scope.get()
                    if task_scope is not None:
                        company, task_actor = task_scope
                        if str(organization_id) != company or not tx.one(
                            "SELECT farm.runtime_task_validate(%s,%s) AS allowed", (company, task_actor)
                        )["allowed"]:
                            fail("SCOPE_FORBIDDEN", "公司或独立任务身份已停用，停止本次处理", 403)
                    tx.platform_permission_admin = platform_permission_admin
                    tx.platform_super_admin = platform_super_admin
                    tx.trusted_company_permission_owner = trusted_company_permission_owner
                    tx.owner_permission_admin = owner_permission_admin
                    tx.screen_surface = bool(screen_surface or screen_account)
                    if screen_account:
                        allowed = [str(value) for value in tx.one(
                            "SELECT farm.current_screen_account_stations() AS stations"
                        )["stations"] or []]
                        if not allowed:
                            fail("SCOPE_FORBIDDEN", "当前大屏账号尚未关联本公司塘口读取权限", 403)
                        tx.screen_stations = allowed
                        tx.iam_stations = [
                            str(value) for value in (allowed if iam_stations is None else iam_stations)
                            if str(value) in allowed
                        ]
                    elif insurer_view is not None:
                        # 保险查看的范围只由授权定，不受电脑账号的基地范围影响
                        tx.iam_stations = None
                    else:
                        tx.iam_stations = (
                            None if organization_id and tx.is_company_permission_owner() else iam_stations
                        )
                    result = operation(tx)
                return serializable(result)
            except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
                if attempt == 2:
                    fail("RETRYABLE_UNAVAILABLE", "并发写入繁忙，请使用原命令重试", 503)
            except psycopg.OperationalError:
                fail("RETRYABLE_UNAVAILABLE", "数据服务暂时不可用，请使用原命令重试", 503)
            except psycopg.errors.UniqueViolation:
                fail("VERSION_CONFLICT", "记录或有效范围已变化，请核对当前内容", 409)
            except (psycopg.errors.ForeignKeyViolation, psycopg.errors.CheckViolation):
                fail("VALIDATION_FAILED", "引用归属或字段约束不符合要求", 422)

    def session(self, user_id, organization_id=None, family_id=None):
        token = secrets.token_urlsafe(40)

        def create(tx):
            user = tx.one(
                """SELECT user_id,display_name,version FROM farm.business_users WHERE user_id=%s AND
status='ACTIVE'""",
                (user_id,),
            )
            if not user:
                fail("AUTH_REQUIRED", "身份已失效", 401)
            if organization_id:
                tx.membership()
            tx.insert(
                "app_sessions",
                {
                    "user_id": user_id,
                    "organization_id": organization_id,
                    "scope_kind": "COMPANY" if organization_id else "IDENTITY",
                    "token_hash": digest(token),
                    "family_id": family_id or uuid4(),
                    "expires_at": datetime.now(UTC) + timedelta(hours=12),
                },
            )
            return {
                "access_token": token,
                "token_type": "Bearer",
                "user": user,
                "organization_id": organization_id,
                "scope_kind": "COMPANY" if organization_id else "IDENTITY",
            }

        return self.run(user_id, organization_id, create)

    def authenticate(self, token):
        row = self.run(
            None,
            None,
            lambda tx: tx.one(
                "SELECT * FROM farm.app_sessions WHERE token_hash=%s AND revoked_at IS NULL AND expires_at>now()",
                (digest(token),),
            ),
            token_hash=digest(token),
        )
        if not row:
            fail("AUTH_REQUIRED", "请重新登录", 401)
        user = self.run(
            row["user_id"],
            None,
            lambda tx: tx.one("SELECT status FROM farm.business_users WHERE user_id=%s", (row["user_id"],)),
        )
        if not user or user["status"] != "ACTIVE":
            fail("AUTH_REQUIRED", "身份已停用", 401)
        return row

    def linked_actor(self, admin_id):
        return self.run(
            None,
            None,
            lambda tx: tx.one(
                "SELECT user_id FROM farm.business_users WHERE linked_admin_user_id=%s AND status='ACTIVE'",
                (admin_id,),
            ),
            admin_id=admin_id,
        )

    def ensure_admin_actor(self, admin_id, organization_id=None):
        value = self.run(
            None,
            organization_id,
            lambda tx: tx.one("SELECT farm.ensure_current_admin_actor() AS value")["value"],
            admin_id=admin_id,
        )
        if value.get("error"):
            fail("SCOPE_FORBIDDEN", "该电脑登录尚未获本公司农事管理资格，或业务身份已停用", 403)
        return value

    def wechat_user(self, verified_identity):
        identity = m.WechatIdentity.model_validate(verified_identity)
        verified = identity.model_dump()
        existing = self.run(
            None,
            None,
            lambda tx: tx.one(
                "SELECT user_id FROM farm.wechat_identities WHERE appid=%s AND openid=%s",
                (identity.appid, identity.openid),
            ),
            verified_wechat=verified,
        )
        if existing:
            return existing["user_id"]
        user_id = uuid4()

        def create(tx):
            tx.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (digest([identity.appid, identity.openid]),),
            )
            old = tx.one(
                "SELECT user_id FROM farm.wechat_identities WHERE appid=%s AND openid=%s",
                (identity.appid, identity.openid),
            )
            if old:
                return old["user_id"]
            tx.insert("business_users", {"user_id": user_id, "display_name": "新用户"})
            tx.insert("wechat_identities", {"user_id": user_id, **verified})
            return str(user_id)

        return self.run(user_id, None, create, verified_wechat=verified)


class PageRows(list):
    def __init__(self, rows, next_cursor=None, has_more=False, total=None):
        super().__init__(rows)
        self.next_cursor = next_cursor
        self.has_more = has_more
        self.total = total
