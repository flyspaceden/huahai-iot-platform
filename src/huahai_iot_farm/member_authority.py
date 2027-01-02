"""谁能管谁（设计 §5.6，第四期计划“规则”一节）：所有会改人的接口都在同一事务、成员行加锁之后过这里。

- 公司超级管理员（有效任命）/ 进入公司的平台超级管理员 → SUPER_ADMIN：可管本公司所有人（011 守卫照旧：
  不能改 / 停自己、最后一位超管不能改 / 停）。
- 在用的场长（MANAGER；没有有效任命的 COMPANY_ADMIN 职责按场长算）→ STATION_MANAGER。
  本基地 = 他在用的“整个基地”范围行的基地；范围是全公司的场长 = 本公司全部基地；
  只有塘 / 组范围的旧场长本基地为空。
- 其他 → NONE，不能管人。

场长能管某人须同时满足：不是自己；对方职责不是场长 / 公司超级管理员、也没有有效超管任命；
对方范围方式是 SCOPED；
对方每一条保留的范围行（valid_until 为空或未到，停用的人也算）都落在本基地（公司级仓库不算），且至少有一条；
对方没有关联旧后台账号。场长设的新职责只能是技术员 / 养殖员 / 仓管员 / 设备员 / 只看 / 只看大屏，新范围只能是本基地内的
“整个基地”或“指定的塘”，不能是全公司。界面隐藏不能代替这里。
“只看大屏”（第六期）的范围只能是全公司或整个基地（大屏按基地显示），不能是塘 / 组 / 仓库。
"""

from __future__ import annotations

from dataclasses import dataclass

from .repository import fail

SUPER_ADMIN, STATION_MANAGER, NONE = "SUPER_ADMIN", "STATION_MANAGER", "NONE"
MANAGER_ASSIGNABLE = ("TECHNICIAN", "FARMER", "WAREHOUSE", "EQUIPMENT", "OBSERVER", "SCREEN_VIEWER")
SUPER_ASSIGNABLE = ("COMPANY_ADMIN", "MANAGER", *MANAGER_ASSIGNABLE)
# 场长与仓管员的范围只能是全公司或整个基地
STATION_ONLY_ROLES = frozenset({"MANAGER", "WAREHOUSE"})
SCREEN_VIEWER = "SCREEN_VIEWER"

SELF = ("CANNOT_CHANGE_SELF", "不能停用自己或修改自己的职责，请由另一位超级管理员操作", 403)
NOT_MANAGER = ("SCOPE_FORBIDDEN", "当前账号不能管理人员", 403)
SUPER_ONLY = ("SCOPE_FORBIDDEN", "这项操作只能由公司超级管理员处理", 403)
OUTSIDE = ("MEMBER_OUTSIDE_STATION", "这个人不只在你管的基地，请由公司超级管理员处理", 403)
LEGACY_ADMIN = ("MEMBER_OUTSIDE_STATION", "这个人有电脑后台旧账号，请由公司超级管理员处理", 403)
PEER = ("ROLE_NOT_ASSIGNABLE", "场长和公司超级管理员只能由公司超级管理员管理", 403)
ROLE_FORBIDDEN = ("ROLE_NOT_ASSIGNABLE", "场长只能安排技术员、养殖员、仓管员、设备员、只看和只看大屏", 403)
SCOPE_OUTSIDE = ("SCOPE_OUTSIDE_STATION", "只能安排到你管的基地", 403)
SCOPE_REQUIRED = ("SCOPE_REQUIRED", "请选择范围", 422)
SCOPE_MODE = ("SCOPE_MODE_NOT_ALLOWED", "场长和仓管员的范围只能是全公司或整个基地", 422)
SCREEN_SCOPE = ("SCOPE_MODE_NOT_ALLOWED", "“只看大屏”的范围只能是全公司或整个基地，不能只选塘、地块、组或仓库", 422)
RESERVED = ("SUPER_ADMIN_ROLE_RESERVED", "公司超级管理员请在‘公司设置’里添加", 409)

# 一条范围行落在哪个基地：站 = 本身；组 / 塘 / 仓库 = 所在基地（公司级仓库为空）
ROW_STATION_SQL = """SELECT s.membership_id,s.scope_id,s.station_id,s.group_id,s.unit_id,s.warehouse_id,
  coalesce(s.station_id,g.station_id,pu.station_id,w.station_id) AS resolved_station
  FROM farm.member_scopes s
  LEFT JOIN farm.management_groups g ON g.organization_id=s.organization_id AND g.group_id=s.group_id
  LEFT JOIN farm.production_units pu ON pu.organization_id=s.organization_id AND pu.unit_id=s.unit_id
  LEFT JOIN farm.warehouses w ON w.organization_id=s.organization_id AND w.warehouse_id=s.warehouse_id
  WHERE s.organization_id=%s AND s.membership_id=ANY(%s::uuid[])
  AND (s.valid_until IS NULL OR s.valid_until>now())
  AND (s.valid_until IS NULL OR s.valid_until>s.valid_from)"""

# 列表过滤：至少一条保留的范围行落在给定基地
VISIBLE_SQL = """EXISTS(SELECT 1 FROM farm.member_scopes s
  LEFT JOIN farm.management_groups g ON g.organization_id=s.organization_id AND g.group_id=s.group_id
  LEFT JOIN farm.production_units pu ON pu.organization_id=s.organization_id AND pu.unit_id=s.unit_id
  LEFT JOIN farm.warehouses w ON w.organization_id=s.organization_id AND w.warehouse_id=s.warehouse_id
  WHERE s.organization_id=m.organization_id AND s.membership_id=m.membership_id
  AND (s.valid_until IS NULL OR s.valid_until>now()) AND (s.valid_until IS NULL OR s.valid_until>s.valid_from)
  AND coalesce(s.station_id,g.station_id,pu.station_id,w.station_id)=ANY(%s::uuid[]))"""


@dataclass(frozen=True)
class Authority:
    kind: str
    station_ids: frozenset[str]
    all_company: bool
    membership_id: str | None

    @property
    def is_super(self):
        return self.kind == SUPER_ADMIN

    @property
    def is_station_manager(self):
        return self.kind == STATION_MANAGER

    @property
    def assignable_roles(self):
        return list(
            SUPER_ASSIGNABLE if self.is_super else MANAGER_ASSIGNABLE if self.is_station_manager else ()
        )


def company_stations(tx):
    cache = tx.__dict__.get("_company_stations")
    if cache is None:
        cache = {
            str(row["station_id"]): row["name"]
            for row in tx.all(
                "SELECT station_id,name FROM iot.stations WHERE organization_id=%s ORDER BY name,station_id",
                (tx.org,),
            )
        }
        tx.__dict__["_company_stations"] = cache
    return cache


def authority(tx) -> Authority:
    cached = tx.__dict__.get("_member_authority")
    if cached is not None:
        return cached
    member = tx.one(
        """SELECT m.membership_id,m.role_code,m.scope_mode FROM farm.company_memberships m
        JOIN farm.business_users b ON b.user_id=m.user_id
        WHERE m.organization_id=%s AND m.user_id=%s AND m.status='ACTIVE' AND b.status='ACTIVE'""",
        (tx.org, tx.actor),
    )
    membership_id = str(member["membership_id"]) if member else None
    if tx.is_company_permission_owner():
        result = Authority(SUPER_ADMIN, frozenset(company_stations(tx)), True, membership_id)
    elif member and member["role_code"] in {"MANAGER", "COMPANY_ADMIN"}:
        if member["scope_mode"] == "ALL_COMPANY":
            result = Authority(STATION_MANAGER, frozenset(company_stations(tx)), True, membership_id)
        else:
            rows = tx.all(
                """SELECT DISTINCT station_id FROM farm.member_scopes
                WHERE organization_id=%s AND membership_id=%s AND station_id IS NOT NULL
                AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())""",
                (tx.org, member["membership_id"]),
            )
            result = Authority(
                STATION_MANAGER, frozenset(str(row["station_id"]) for row in rows), False, membership_id
            )
    else:
        result = Authority(NONE, frozenset(), False, membership_id)
    tx.__dict__["_member_authority"] = result
    return result


def require_manager(tx) -> Authority:
    auth = authority(tx)
    if auth.kind == NONE:
        fail(*NOT_MANAGER)
    return auth


def require_super_admin(tx) -> Authority:
    auth = authority(tx)
    if not auth.is_super:
        fail(*SUPER_ONLY)
    return auth


def scope_rows(tx, membership_ids):
    """保留的范围行（含停用的人、含未来生效的），按成员分组，带所在基地。"""
    ids = [str(value) for value in membership_ids]
    grouped = {value: [] for value in ids}
    if ids:
        for row in tx.all(ROW_STATION_SQL, (tx.org, ids)):
            grouped.setdefault(str(row["membership_id"]), []).append(row)
    return grouped


def identity_flags(tx):
    cache = tx.__dict__.get("_identity_flags")
    if cache is None and authority(tx).kind == NONE:
        cache = {}  # 不能管人的会话：SQL 拒绝（SCOPE_FORBIDDEN），名单上的微信 / 旧账号标记按空处理
        tx.__dict__["_identity_flags"] = cache
    if cache is None:
        cache = {
            str(row["user_id"]): row for row in tx.all("SELECT * FROM farm.company_member_identity_flags()")
        }
        tx.__dict__["_identity_flags"] = cache
    return cache


def is_owner(tx, member):
    if "is_company_permission_owner" in member:
        return bool(member["is_company_permission_owner"])
    return bool(
        tx.one(
            "SELECT farm.current_company_member_is_permission_owner(%s) AS owner", (member["membership_id"],)
        )["owner"]
    )


def visible(auth, rows):
    if auth.kind != STATION_MANAGER:
        return auth.is_super
    return any(
        row["resolved_station"] is not None and str(row["resolved_station"]) in auth.station_ids
        for row in rows
    )


def refusal(tx, auth, member, rows=None):
    """场长管不了这个人的原因（None = 能管）；公司超级管理员只拦自己。"""
    if str(member["user_id"]) == str(tx.actor):
        return SELF
    if auth.is_super:
        return None
    if auth.kind != STATION_MANAGER:
        return NOT_MANAGER
    if member["role_code"] in {"MANAGER", "COMPANY_ADMIN"} or is_owner(tx, member):
        return PEER
    if rows is None:
        rows = scope_rows(tx, [member["membership_id"]])[str(member["membership_id"])]
    if (
        member["scope_mode"] != "SCOPED"
        or not rows
        or any(
            row["resolved_station"] is None or str(row["resolved_station"]) not in auth.station_ids
            for row in rows
        )
    ):
        return OUTSIDE
    flags = identity_flags(tx).get(str(member["user_id"]))
    if flags and flags["legacy_admin"]:
        return LEGACY_ADMIN
    return None


def _cleared(tx):
    return tx.__dict__.setdefault("_member_gate_cleared", set())


def clear(tx, membership_id):
    """本事务里已经核验过的成员（如刚通过申请 / 刚添加的人），后续同一流程的写入不再按“原范围”重查。"""
    _cleared(tx).add(str(membership_id))


def check_target(tx, member):
    if str(member["membership_id"]) in _cleared(tx):
        return
    reason = refusal(tx, authority(tx), member)
    if reason:
        fail(*reason)
    clear(tx, member["membership_id"])


def check_role(tx, role_code):
    if role_code == "COMPANY_ADMIN":
        fail(*RESERVED)
    auth = require_manager(tx)
    if auth.is_station_manager and role_code not in MANAGER_ASSIGNABLE:
        fail(*ROLE_FORBIDDEN)


def check_scope_mode(tx, scope_mode):
    if scope_mode == "ALL_COMPANY" and authority(tx).is_station_manager:
        fail(*SCOPE_OUTSIDE)


def check_scope_rows(tx, scopes):
    """旧接口的范围行（站 / 组 / 塘 / 仓库）：场长只能设到本基地内。"""
    auth = authority(tx)
    if not auth.is_station_manager:
        return
    for scope in scopes:
        values = scope.model_dump() if hasattr(scope, "model_dump") else dict(scope)
        if values.get("station_id"):
            station = values["station_id"]
        else:
            kind = next(k for k in ("group", "unit", "warehouse") if values.get(k + "_id"))
            table = {
                "group": "farm.management_groups",
                "unit": "farm.production_units",
                "warehouse": "farm.warehouses",
            }[kind]
            row = tx.one(
                f"SELECT station_id FROM {table} WHERE organization_id=%s AND {kind}_id=%s",
                (tx.org, values[kind + "_id"]),
            )
            station = row["station_id"] if row else None
        if station is None or str(station) not in auth.station_ids:
            fail(*SCOPE_OUTSIDE)


def check_screen_viewer_scopes(role_code, scopes):
    """只看大屏：范围行只能是整个基地（旧接口的站 / 组 / 塘 / 仓库范围行）。"""
    if role_code != SCREEN_VIEWER:
        return
    for scope in scopes:
        values = scope.model_dump() if hasattr(scope, "model_dump") else dict(scope)
        others = any(values.get(kind + "_id") for kind in ("group", "unit", "warehouse"))
        if not values.get("station_id") or others:
            fail(*SCREEN_SCOPE)


def check_screen_viewer_rows(tx, membership_id):
    """改成只看大屏时：已有的保留范围行也只能是整个基地。"""
    rows = scope_rows(tx, [membership_id])[str(membership_id)]
    if any(row["station_id"] is None for row in rows):
        fail(*SCREEN_SCOPE)


def check_assignment(tx, role_code, scope):
    """新接口的职责 + 范围（ScopeInput）。返回 {mode, scope_mode, station_ids, unit_ids}。"""
    check_role(tx, role_code)
    auth = authority(tx)
    if scope is None:
        fail(*SCOPE_REQUIRED)
    if role_code in STATION_ONLY_ROLES and scope.mode == "UNITS":
        fail(*SCOPE_MODE)
    if role_code == SCREEN_VIEWER and scope.mode == "UNITS":
        fail(*SCREEN_SCOPE)
    stations = [str(value) for value in scope.station_ids or []]
    units = [str(value) for value in scope.unit_ids or []]
    known = company_stations(tx)
    if any(value not in known for value in stations):
        fail("VALIDATION_FAILED", "所选基地不存在或不属于本公司", 422)
    unit_stations = {}
    if units:
        unit_stations = {
            str(row["unit_id"]): str(row["station_id"]) if row["station_id"] else None
            for row in tx.all(
                "SELECT unit_id,station_id FROM farm.production_units WHERE organization_id=%s "
                "AND unit_id=ANY(%s::uuid[])",
                (tx.org, units),
            )
        }
        if len(unit_stations) != len(units):
            fail("VALIDATION_FAILED", "所选塘或地块不存在或不属于本公司", 422)
    if auth.is_station_manager:
        if scope.mode == "ALL_COMPANY":
            fail(*SCOPE_OUTSIDE)
        targets = stations if scope.mode == "STATIONS" else list(unit_stations.values())
        if any(value is None or value not in auth.station_ids for value in targets):
            fail(*SCOPE_OUTSIDE)
    return {
        "mode": scope.mode,
        "scope_mode": "ALL_COMPANY" if scope.mode == "ALL_COMPANY" else "SCOPED",
        "station_ids": stations,
        "unit_ids": units,
    }
