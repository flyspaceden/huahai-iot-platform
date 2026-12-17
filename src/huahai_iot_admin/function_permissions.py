"""固定功能授权叠加现有IAM；不修改角色、资源范围、MFA或高风险复核。"""

from __future__ import annotations

import base64
import json
from copy import deepcopy
from datetime import UTC, datetime
from threading import RLock
from uuid import UUID

from psycopg.types.json import Jsonb

from .iam_management import effective_user
from .metadata_repository import MetadataRepositoryError
from .models import AdminUser, SystemRole, UserStatus
from .security import canonical_json_hash

PERMISSION_CATALOG = [
    {
        "code": "admin_job:create",
        "label": "后台任务 · 新建",
        "group": "admin_job",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": True,
    },
    {
        "code": "admin_job:read",
        "label": "后台任务 · 查看",
        "group": "admin_job",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": True,
    },
    {
        "code": "advice:create",
        "label": "AI建议 · 新建",
        "group": "advice",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "advice:read",
        "label": "AI建议 · 查看",
        "group": "advice",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "advice:review",
        "label": "AI建议 · 复核",
        "group": "advice",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "alert:ack",
        "label": "预警 · 确认",
        "group": "alert",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "alert:dispose",
        "label": "预警 · 处理",
        "group": "alert",
        "risk_level": "HIGH",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "alert:read",
        "label": "预警 · 查看",
        "group": "alert",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "audit:export",
        "label": "审计 · 导出",
        "group": "audit",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": True,
    },
    {
        "code": "audit:read",
        "label": "审计 · 查看",
        "group": "audit",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": True,
    },
    {
        "code": "batch:cancel",
        "label": "养殖批次 · 取消",
        "group": "batch",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "batch:read",
        "label": "养殖批次 · 查看",
        "group": "batch",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "batch:update",
        "label": "养殖批次 · 档案维护",
        "group": "batch",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "change_request:read",
        "label": "change_request · 查看",
        "group": "change_request",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "feeding:prepare",
        "label": "智能饲喂 · 准备执行",
        "group": "feeding",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "feeding:read",
        "label": "智能饲喂 · 查看",
        "group": "feeding",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "feeding:review",
        "label": "智能饲喂 · 复核",
        "group": "feeding",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "feeding:safety_lock",
        "label": "智能饲喂 · 安全锁定",
        "group": "feeding",
        "risk_level": "HIGH",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "feeding:safety_release",
        "label": "智能饲喂 · 安全解锁",
        "group": "feeding",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "gateway:activate",
        "label": "网关 · 启用",
        "group": "gateway",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "gateway:credential:rotate",
        "label": "网关 · 轮换凭据",
        "group": "gateway",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "gateway:create",
        "label": "网关 · 新增",
        "group": "gateway",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "gateway:read",
        "label": "网关 · 查看",
        "group": "gateway",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "gateway:revoke",
        "label": "网关 · 撤销",
        "group": "gateway",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "gateway:update",
        "label": "网关 · 档案维护",
        "group": "gateway",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "iam:mfa:enroll",
        "label": "人员与权限 · 登记",
        "group": "iam",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
        "delegable": False,
    },
    {
        "code": "iam:role:assign",
        "label": "人员与权限 · 分配",
        "group": "iam",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
        "delegable": False,
    },
    {
        "code": "iam:role:read",
        "label": "人员与权限 · 查看",
        "group": "iam",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "iam:scope:assign",
        "label": "人员与权限 · 分配",
        "group": "iam",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
        "delegable": False,
    },
    {
        "code": "iam:user:create",
        "label": "人员与权限 · 新建",
        "group": "iam",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
        "delegable": False,
    },
    {
        "code": "iam:user:read",
        "label": "人员与权限 · 查看",
        "group": "iam",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
        "delegable": False,
    },
    {
        "code": "iam:user:update",
        "label": "人员与权限 · 档案维护",
        "group": "iam",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
        "delegable": False,
    },
    {
        "code": "inspection:create",
        "label": "检验 · 新建",
        "group": "inspection",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "inspection:finalize",
        "label": "检验 · 完成",
        "group": "inspection",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "inspection:read",
        "label": "检验 · 查看",
        "group": "inspection",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "metric:change",
        "label": "指标 · 变更",
        "group": "metric",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": True,
    },
    {
        "code": "metric:read",
        "label": "指标 · 查看",
        "group": "metric",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "organization:read",
        "label": "公司 · 查看",
        "group": "organization",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "organization:update",
        "label": "公司 · 档案维护",
        "group": "organization",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": True,
    },
    {
        "code": "screen:configure",
        "label": "大屏 · 配置",
        "group": "screen",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "screen:publish",
        "label": "大屏 · 发布",
        "group": "screen",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "screen:read",
        "label": "大屏 · 查看",
        "group": "screen",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "sensor:calibrate",
        "label": "传感器 · 标定",
        "group": "sensor",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "sensor:create",
        "label": "传感器 · 新增",
        "group": "sensor",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "sensor:move",
        "label": "传感器 · 换盒",
        "group": "sensor",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "sensor:read",
        "label": "传感器 · 查看",
        "group": "sensor",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "sensor:update",
        "label": "传感器 · 档案维护",
        "group": "sensor",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "station:read",
        "label": "基地 · 查看",
        "group": "station",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "station:update",
        "label": "基地 · 档案维护",
        "group": "station",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "system:read",
        "label": "系统 · 查看",
        "group": "system",
        "risk_level": "SENSITIVE",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "telemetry:correct",
        "label": "遥测数据 · 更正",
        "group": "telemetry",
        "risk_level": "HIGH",
        "maker_checker_required": True,
        "platform_only": False,
    },
    {
        "code": "telemetry:read",
        "label": "遥测数据 · 查看",
        "group": "telemetry",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "surface.backend.access",
        "label": "进入管理后台",
        "group": "surface",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "surface.screen.access",
        "label": "进入只读大屏",
        "group": "surface",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
    {
        "code": "iam:permissions:manage",
        "label": "公司超级管理员管理功能权限",
        "group": "iam",
        "risk_level": "HIGH",
        "maker_checker_required": False,
        "platform_only": False,
        "delegable": False,
    },
    {
        "code": "screen:template-manage",
        "label": "公司大屏模板管理",
        "group": "screen",
        "risk_level": "NORMAL",
        "maker_checker_required": False,
        "platform_only": False,
    },
]
ROLE_DEFAULTS = {
    "CONTROL_OPERATOR": [
        "advice:read",
        "alert:ack",
        "alert:read",
        "batch:read",
        "change_request:read",
        "feeding:prepare",
        "feeding:read",
        "feeding:safety_lock",
        "feeding:safety_release",
        "gateway:read",
        "iam:mfa:enroll",
        "metric:read",
        "organization:read",
        "sensor:read",
        "station:read",
        "surface.backend.access",
        "surface.screen.access",
        "telemetry:read",
    ],
    "AI_ANALYST": [
        "advice:create",
        "advice:read",
        "alert:read",
        "batch:read",
        "change_request:read",
        "iam:mfa:enroll",
        "inspection:read",
        "metric:read",
        "organization:read",
        "sensor:read",
        "station:read",
        "surface.backend.access",
        "surface.screen.access",
        "telemetry:read",
    ],
    "ORG_ADMIN": [
        "advice:read",
        "alert:ack",
        "alert:dispose",
        "alert:read",
        "batch:cancel",
        "batch:read",
        "batch:update",
        "change_request:read",
        "feeding:read",
        "gateway:activate",
        "gateway:credential:rotate",
        "gateway:read",
        "gateway:revoke",
        "gateway:update",
        "iam:mfa:enroll",
        "iam:role:assign",
        "iam:role:read",
        "iam:scope:assign",
        "iam:user:create",
        "iam:user:read",
        "iam:user:update",
        "inspection:create",
        "inspection:finalize",
        "inspection:read",
        "metric:read",
        "organization:read",
        "screen:configure",
        "screen:publish",
        "screen:read",
        "screen:template-manage",
        "sensor:calibrate",
        "sensor:read",
        "sensor:update",
        "station:read",
        "station:update",
        "surface.backend.access",
        "surface.screen.access",
        "system:read",
        "telemetry:read",
    ],
    "REVIEWER": [
        "advice:read",
        "advice:review",
        "alert:dispose",
        "alert:read",
        "audit:read",
        "batch:cancel",
        "batch:read",
        "change_request:read",
        "feeding:read",
        "feeding:review",
        "gateway:read",
        "iam:mfa:enroll",
        "inspection:finalize",
        "inspection:read",
        "metric:change",
        "metric:read",
        "organization:read",
        "sensor:calibrate",
        "sensor:read",
        "station:read",
        "surface.backend.access",
        "surface.screen.access",
        "telemetry:correct",
        "telemetry:read",
    ],
    "STATION_OPERATOR": [
        "advice:read",
        "alert:ack",
        "alert:read",
        "batch:cancel",
        "batch:read",
        "batch:update",
        "change_request:read",
        "feeding:read",
        "feeding:safety_lock",
        "gateway:read",
        "gateway:update",
        "iam:mfa:enroll",
        "inspection:read",
        "metric:read",
        "screen:read",
        "sensor:read",
        "sensor:update",
        "station:read",
        "station:update",
        "surface.backend.access",
        "surface.screen.access",
        "telemetry:read",
    ],
    "PLATFORM_SUPER_ADMIN": [
        "admin_job:create",
        "admin_job:read",
        "advice:create",
        "advice:read",
        "advice:review",
        "alert:ack",
        "alert:dispose",
        "alert:read",
        "audit:export",
        "audit:read",
        "batch:cancel",
        "batch:read",
        "batch:update",
        "change_request:read",
        "feeding:prepare",
        "feeding:read",
        "feeding:review",
        "feeding:safety_lock",
        "feeding:safety_release",
        "gateway:activate",
        "gateway:credential:rotate",
        "gateway:read",
        "gateway:revoke",
        "gateway:update",
        "iam:mfa:enroll",
        "iam:role:assign",
        "iam:role:read",
        "iam:scope:assign",
        "iam:user:create",
        "iam:user:read",
        "iam:user:update",
        "inspection:create",
        "inspection:finalize",
        "inspection:read",
        "metric:change",
        "metric:read",
        "organization:read",
        "organization:update",
        "screen:configure",
        "screen:publish",
        "screen:read",
        "screen:template-manage",
        "sensor:calibrate",
        "sensor:read",
        "sensor:update",
        "station:read",
        "station:update",
        "surface.backend.access",
        "surface.screen.access",
        "system:read",
        "telemetry:correct",
        "telemetry:read",
        "iam:permissions:manage",
    ],
    "INSPECTOR": [
        "alert:read",
        "batch:read",
        "change_request:read",
        "iam:mfa:enroll",
        "inspection:create",
        "inspection:finalize",
        "inspection:read",
        "organization:read",
        "station:read",
        "surface.backend.access",
        "surface.screen.access",
        "telemetry:read",
    ],
    "AUDITOR": [
        "admin_job:read",
        "advice:read",
        "alert:read",
        "audit:export",
        "audit:read",
        "batch:read",
        "change_request:read",
        "feeding:read",
        "gateway:read",
        "iam:mfa:enroll",
        "inspection:read",
        "metric:read",
        "organization:read",
        "screen:read",
        "sensor:read",
        "station:read",
        "surface.backend.access",
        "surface.screen.access",
        "system:read",
        "telemetry:read",
    ],
    "VIEWER": [
        "advice:read",
        "alert:read",
        "batch:read",
        "change_request:read",
        "feeding:read",
        "gateway:read",
        "iam:mfa:enroll",
        "inspection:read",
        "metric:read",
        "organization:read",
        "screen:read",
        "sensor:read",
        "station:read",
        "surface.backend.access",
        "surface.screen.access",
        "telemetry:read",
    ],
}
PERMISSION_CODES = frozenset(item["code"] for item in PERMISSION_CATALOG)
CREATE_COMPATIBILITY = {
    "gateway:create": "gateway:update", "sensor:create": "sensor:update", "sensor:move": "gateway:update",
}
SURFACE_MODES = frozenset({"BACKEND_AND_SCREEN", "SCREEN_ONLY"})
NON_DELEGABLE = frozenset(p["code"] for p in PERMISSION_CATALOG if not p.get("delegable", True))
PLATFORM_ONLY = frozenset(p["code"] for p in PERMISSION_CATALOG if p.get("platform_only"))
HIGH_RISK = frozenset(p["code"] for p in PERMISSION_CATALOG if p["risk_level"] == "HIGH")


def _failure(status, code, message):
    raise MetadataRepositoryError(status, code, message)


def catalog():
    return deepcopy(PERMISSION_CATALOG)


def baseline(user):
    allowed = set().union(*(set(ROLE_DEFAULTS.get(str(role), ())) for role in user.roles))
    allowed.update(code for code, legacy in CREATE_COMPATIBILITY.items() if legacy in allowed)
    return allowed


class MemoryFunctionPermissionStore:
    def __init__(self, owners=()):
        self.lock = RLock()
        self.values = {}
        self.receipts = {}
        self.audit = []
        self.owners = {
            (user_id, org): {
                "user_id": user_id,
                "organization_id": org,
                "version": 1,
                "state": "ACTIVE",
                "appointed_by": None,
            }
            for user_id, org in owners
        }
        self.owner_events = []
        self.owner_receipts = {}
        # 保险电脑账号（迁移 075 iam.insurer_screen_accounts）：admin_user_id → {"insurer": {…} | None}
        self.insurer_screens = {}

    def insurer_screen_identity(self, user_id):
        with self.lock:
            return deepcopy(self.insurer_screens.get(user_id))

    def is_company_owner(self, user_id, organization_id):
        with self.lock:
            return self.owners.get((user_id, organization_id), {}).get("state") == "ACTIVE"

    def read(self, user_id, organization_id, *, actor_id=None):
        with self.lock:
            state = deepcopy(
                self.values.get(
                    (user_id, organization_id),
                    {
                        "user_id": user_id,
                        "organization_id": organization_id,
                        "version": 0,
                        "grants": [],
                        "surface_mode": "BACKEND_AND_SCREEN",
                    },
                )
            )
            state["is_company_permission_owner"] = self.is_company_owner(user_id, organization_id)
            state["has_active_owner_appointment"] = self.is_company_owner(user_id, organization_id)
            return state

    def list_owners(self, organization_id, *, actor_id):
        with self.lock:
            return deepcopy([row for (uid, org), row in self.owners.items() if org == organization_id])

    def set_owner(
        self,
        user_id,
        organization_id,
        *,
        actor_id,
        expected_version,
        state,
        reason,
        command_id,
        at,
        authorize,
        eligible,
        allow_last=False,
    ):
        body = dict(
            user_id=user_id,
            organization_id=organization_id,
            expected_version=expected_version,
            state=state,
            reason=reason,
        )
        hashed = canonical_json_hash(body)
        with self.lock:
            authorize()
            key = (actor_id, command_id)
            if key in self.owner_receipts:
                old_hash, result = self.owner_receipts[key]
                if old_hash != hashed:
                    _failure(409, "COMMAND_PAYLOAD_CONFLICT", "相同命令包含不同任命内容。")
                return {**deepcopy(result), "replayed": True}
            if state == "ACTIVE":
                settings = self.read(user_id, organization_id)
                if settings["surface_mode"] == "SCREEN_ONLY" or any(
                    g["permission_code"] == "surface.backend.access" and not g["allowed"]
                    for g in settings["grants"]
                ):
                    _failure(409, "OWNER_REQUIRES_BACKEND", "请先开放该人员后台使用面，再设为公司超级管理员。")
            old = self.owners.get((user_id, organization_id))
            if (old["version"] if old else 0) != expected_version:
                _failure(409, "VERSION_CONFLICT", "公司超级管理员设置已有新版本。")
            if old and old["state"] == state:
                _failure(409, "OWNER_STATE_UNCHANGED", "该负责人关系状态没有变化。")
            if (
                state == "REVOKED"
                and old
                and old["state"] == "ACTIVE"
                and not allow_last
                and not any(
                    uid != user_id
                    for (uid, org), row in self.owners.items()
                    if org == organization_id and row["state"] == "ACTIVE" and eligible(uid)
                )
            ):
                _failure(
                    409, "LAST_COMPANY_PERMISSION_OWNER", "请先指定接任的公司超级管理员，再撤销最后一位公司超级管理员。"
                )
            if state == "REVOKED" and not old:
                _failure(409, "OWNER_NOT_ACTIVE", "该人员不是现任公司超级管理员。")
            result = {
                **(old or {}),
                "user_id": user_id,
                "organization_id": organization_id,
                "version": expected_version + 1,
                "state": state,
                "updated_at": at.isoformat(),
                "replayed": False,
            }
            if state == "ACTIVE":
                result.update(appointed_by=actor_id, appointed_at=at.isoformat())
            self.owners[(user_id, organization_id)] = deepcopy(result)
            self.owner_events.append(
                dict(
                    actor_id=actor_id,
                    organization_id=organization_id,
                    user_id=user_id,
                    before=deepcopy(old),
                    after=deepcopy(result),
                    reason=reason,
                    command_id=command_id,
                )
            )
            self.owner_receipts[key] = (hashed, deepcopy(result))
            return result

    def replace(
        self,
        user_id,
        organization_id,
        *,
        actor_id,
        expected_version,
        grants,
        surface_mode,
        reason,
        command_id,
        at,
    ):
        body = dict(
            user_id=user_id,
            organization_id=organization_id,
            expected_version=expected_version,
            grants=grants,
            surface_mode=surface_mode,
            reason=reason,
        )
        hashed = canonical_json_hash(body)
        with self.lock:
            key = (actor_id, command_id)
            if key in self.receipts:
                old_hash, result = self.receipts[key]
                if old_hash != hashed:
                    _failure(409, "COMMAND_PAYLOAD_CONFLICT", "相同命令包含不同权限变更。")
                return {**deepcopy(result), "replayed": True}
            if self.is_company_owner(user_id, organization_id) and (
                surface_mode == "SCREEN_ONLY"
                or any(g["permission_code"] == "surface.backend.access" and not g["allowed"] for g in grants)
            ):
                _failure(409, "OWNER_REQUIRES_BACKEND", "请先指定接任者并撤销该最高身份，再限制为只大屏。")
            old = self.read(user_id, organization_id)
            if old["version"] != expected_version:
                _failure(409, "VERSION_CONFLICT", "功能权限已有新版本，请刷新后核对。")
            result = {
                **body,
                "version": expected_version + 1,
                "updated_by": actor_id,
                "updated_at": at.isoformat(),
                "replayed": False,
            }
            result.pop("expected_version")
            result.pop("reason")
            self.values[(user_id, organization_id)] = deepcopy(result)
            self.audit.append(
                dict(
                    actor_id=actor_id,
                    user_id=user_id,
                    organization_id=organization_id,
                    before=old,
                    after=deepcopy(result),
                    reason=reason,
                    command_id=command_id,
                    occurred_at=at.isoformat(),
                )
            )
            self.receipts[key] = (hashed, deepcopy(result))
            return result


_NOT_GIVEN = object()


class PostgresFunctionPermissionStore:
    def __init__(self, repository):
        self.repository = repository

    def insurer_screen_identity(self, user_id):
        """不是保险电脑账号 → None；是 → {"kind": "PERSON"|"DISPLAY", "insurer": {insurer_id, name} | None, …}
        （迁移 075 人的账号、077 大屏幕账号）。"""
        rpc = getattr(self.repository, "_rpc", None)
        if rpc is None:
            return None
        return rpc("SELECT admin_rpc.insurer_screen_identity(%s)", (user_id,))

    def read(self, user_id, organization_id, *, actor_id=None):
        action = "function.permissions.self" if actor_id == user_id else "function.permissions.manage"
        return self.repository._protected_rpc(
            action,
            "SELECT admin_rpc.get_function_permissions(%s,%s)",
            (user_id, organization_id),
            organization_id=organization_id,
        )

    def replace(
        self,
        user_id,
        organization_id,
        *,
        actor_id,
        expected_version,
        grants,
        surface_mode,
        reason,
        command_id,
        at,
    ):
        return self.repository._protected_rpc(
            "function.permissions.manage",
            "SELECT admin_rpc.set_function_permissions(%s,%s,%s,%s,%s,%s,%s)",
            (user_id, organization_id, expected_version, Jsonb(grants), surface_mode, reason, command_id),
            organization_id=organization_id,
            write=True,
        )

    def is_company_owner(self, user_id, organization_id):
        return (
            self.repository._protected_rpc(
                "function.permissions.self",
                "SELECT admin_rpc.is_company_permission_owner(%s,%s)",
                (user_id, organization_id),
                organization_id=organization_id,
            )
            is True
        )

    def list_company_users(self, organization_id, after_user_id, limit, *, actor_id):
        return self.repository._protected_rpc(
            "function.permissions.manage",
            "SELECT admin_rpc.list_function_users(%s,%s,%s)",
            (organization_id, after_user_id, limit),
            organization_id=organization_id,
        )

    def list_owners(self, organization_id, *, actor_id):
        return self.repository._protected_rpc(
            "function.permissions.manage",
            "SELECT admin_rpc.list_company_permission_owners(%s)",
            (organization_id,),
            organization_id=organization_id,
        )

    def set_owner(
        self,
        user_id,
        organization_id,
        *,
        actor_id,
        expected_version,
        state,
        reason,
        command_id,
        at,
        authorize,
        eligible,
        allow_last=False,
    ):
        return self.repository._protected_rpc(
            "function.permissions.manage",
            "SELECT admin_rpc.set_company_permission_owner(%s,%s,%s,%s,%s,%s)",
            (user_id, organization_id, expected_version, state, reason, command_id),
            organization_id=organization_id,
            write=True,
        )


class FunctionPermissionService:
    def __init__(self, repository, store=None, clock=None, *, require_mfa: bool = True):
        self.repository = repository
        # 身份验证器开关：False 时不再要求人员已登记验证器（会话等级检查不在此处）。
        self.require_mfa = require_mfa
        self.store = store or (
            PostgresFunctionPermissionStore(repository)
            if hasattr(repository, "_protected_rpc")
            else MemoryFunctionPermissionStore()
        )
        self.clock = clock or (lambda: datetime.now(UTC))
        if isinstance(self.store, MemoryFunctionPermissionStore):
            repository._iam_company_permission_owner_store = self.store

    @staticmethod
    def catalog():
        return catalog()

    def _user(self, identifier):
        if isinstance(self.store, PostgresFunctionPermissionStore) and hasattr(self.repository, "_rpc"):
            # 功能权限只读身份事实，不解密目标的登录凭据；真实登录/MFA仍走原认证Repository。
            value = self.repository._rpc(
                "SELECT admin_rpc.get_user(%s) - ARRAY['password_hash','totp_ciphertext_hex',"
                "'totp_key_version','last_accepted_totp_counter']::text[]",
                (identifier,),
            )
            user = (
                AdminUser(
                    user_id=str(value["user_id"]),
                    login_name=str(value["login_name"]),
                    display_name=str(value["display_name"]),
                    password_hash="",
                    roles=frozenset(SystemRole(role) for role in value.get("roles", [])),
                    organization_scopes=frozenset(str(org) for org in value.get("organization_scopes", [])),
                    station_scopes=frozenset(str(station) for station in value.get("station_scopes", [])),
                    station_scope_restricted=bool(value.get("station_scope_restricted", False)),
                    status=UserStatus(value["status"]),
                    mfa_enabled=value.get("mfa_status") == "ENROLLED",
                    version=int(value["version"]),
                )
                if isinstance(value, dict)
                else None
            )
        else:
            user = self.repository.get_user(identifier)
        if user is None:
            _failure(404, "RESOURCE_NOT_FOUND", "人员不存在或当前不可访问。")
        return effective_user(user, self.clock())

    def _mfa_ok(self, user):
        return not self.require_mfa or user.mfa_enabled

    @staticmethod
    def _scope(user, organization_id, *, read_only=False):
        if SystemRole.PLATFORM_SUPER_ADMIN in user.roles or organization_id in user.organization_scopes:
            return
        if read_only and user.has_global_read_scope:
            return
        _failure(403, "SCOPE_FORBIDDEN", "不在当前公司授权范围。")

    def _manager(self, actor_id, organization_id):
        actor = self._user(actor_id)
        if actor.status is not UserStatus.ACTIVE or not self._mfa_ok(actor):
            _failure(403, "ROLE_FORBIDDEN", "仅具备MFA的有效负责人可管理功能权限。")
        if SystemRole.PLATFORM_SUPER_ADMIN in actor.roles:
            return actor
        if organization_id not in actor.organization_scopes or not self.store.is_company_owner(
            actor_id, organization_id
        ):
            _failure(403, "ROLE_FORBIDDEN", "仅平台超级管理员或本公司现任公司超级管理员可管理功能权限。")
        return actor

    def insurer_screen_identity(self, user):
        """按账号是否登记在 iam.insurer_screen_accounts 判断（与登录方式无关）：不是 → None。"""
        lookup = getattr(self.store, "insurer_screen_identity", None)
        return None if lookup is None else lookup(user.user_id)

    def effective(self, user, organization_id=None, *, surface="BACKEND", insurer_identity=_NOT_GIVEN):
        """insurer_identity：调用方（后台请求入口）本请求已查过的 admin_rpc.insurer_screen_identity 结果，
        给了就直接用、不再查库；没给才自己查。"""
        user = effective_user(user, self.clock())
        screen = self.insurer_screen_identity(user) if insurer_identity is _NOT_GIVEN else insurer_identity
        if screen is not None:
            # 保险电脑账号只看保险大屏：不算角色基线、不退回“无公司范围账号”的后台只读权限。
            # insurer_account：人的账号（扫码登录）PERSON，保险公司大屏幕账号 DISPLAY（迁移 077）
            return {
                "surface_mode": "INSURER_SCREEN",
                "effective_permissions": [],
                "insurer": screen.get("insurer") if user.status is UserStatus.ACTIVE else None,
                "insurer_account": "DISPLAY" if screen.get("kind") == "DISPLAY" else "PERSON",
            }
        if user.status is not UserStatus.ACTIVE:
            return {"version": 0, "grants": [], "effective_permissions": [], "surface_mode": "SCREEN_ONLY"}
        if organization_id is None:
            if len(user.organization_scopes) == 1:
                organization_id = next(iter(user.organization_scopes))
            else:
                if not user.organization_scopes:
                    return {
                        "version": 0,
                        "grants": [],
                        "effective_permissions": sorted(
                            code
                            for code in baseline(user)
                            if SystemRole.PLATFORM_SUPER_ADMIN in user.roles
                            or code.endswith(":read")
                            or code.startswith("surface.")
                        ),
                        "surface_mode": "BACKEND_AND_SCREEN",
                    }
                states = []
                for org in sorted(user.organization_scopes):
                    try:
                        states.append(self._project(
                            user, self.store.read(user.user_id, org, actor_id=user.user_id), surface,
                        ))
                    except MetadataRepositoryError as error:
                        if error.reason_code != "SCOPE_FORBIDDEN":
                            raise
                screen_only = all(state["surface_mode"] == "SCREEN_ONLY" for state in states)
                return {
                    "version": 0,
                    "grants": [],
                    "effective_permissions": sorted(
                        set().union(*(set(state["effective_permissions"]) for state in states))
                    ),
                    "surface_mode": "SCREEN_ONLY" if screen_only else "BACKEND_AND_SCREEN",
                    "organization_permissions": states,
                }
        self._scope(user, organization_id, read_only=True)
        state = self.store.read(user.user_id, organization_id, actor_id=user.user_id)
        result = self._project(user, state, surface)
        return {**result, "organization_permissions": [dict(result)]}

    def _project(self, user, state, surface="BACKEND"):
        # 成员影子账号（SQL 015 iam.farm_member_grants）：grants 已是按职责 + 个人调整派生的全部后台码，
        # 不再叠加旧角色基线与“加盒子/加探头”兼容映射，与 SQL iam.function_override 同一结果。
        derived = bool(state.get("role_derived"))
        allowed = set() if derived or state.get("inherit_role_permissions") is False else baseline(user)
        org = state.get("organization_id")
        owner = (
            bool(state.get("is_company_permission_owner"))
            and user.status is UserStatus.ACTIVE
            and org in user.organization_scopes
            and self._mfa_ok(user)
        )
        if not owner and SystemRole.PLATFORM_SUPER_ADMIN not in user.roles:
            allowed.difference_update(
                {"iam:user:read", "iam:user:create", "iam:user:update", "iam:role:assign", "iam:scope:assign"}
            )
        allowed.discard("iam:permissions:manage")
        if owner or SystemRole.PLATFORM_SUPER_ADMIN in user.roles:
            allowed.add("iam:permissions:manage")
        grants = state.get("grants", [])
        allowed.update(g["permission_code"] for g in grants if g["allowed"])
        allowed.difference_update(g["permission_code"] for g in grants if not g["allowed"])
        explicit = {g["permission_code"] for g in grants}
        for code, legacy in CREATE_COMPATIBILITY.items():
            if code not in explicit and not derived and state.get("inherit_role_permissions") is not False:
                if legacy in allowed:
                    allowed.add(code)
                else:
                    allowed.discard(code)
        if owner:
            allowed.update(item["code"] for item in PERMISSION_CATALOG if not item["platform_only"])
        if SystemRole.PLATFORM_SUPER_ADMIN in user.roles:
            allowed.update(PERMISSION_CODES)
        if not owner and SystemRole.PLATFORM_SUPER_ADMIN not in user.roles:
            allowed.difference_update(NON_DELEGABLE)
        surface_mode = "BACKEND_AND_SCREEN" if owner or SystemRole.PLATFORM_SUPER_ADMIN in user.roles else state["surface_mode"]
        if surface_mode == "SCREEN_ONLY" or surface == "SCREEN":
            allowed.intersection_update({"screen:read", "surface.screen.access"})
        org = state.get("organization_id")
        if (org not in user.organization_scopes and not state.get("linked_company_member")
                and SystemRole.PLATFORM_SUPER_ADMIN not in user.roles):
            allowed = {code for code in allowed if code.endswith(":read") or code.startswith("surface.")}
        return {
            **state,
            "is_company_permission_owner": owner,
            "surface_mode": surface_mode,
            "can_manage_permissions": "iam:permissions:manage" in allowed
            and "surface.backend.access" in allowed,
            "effective_permissions": sorted(allowed),
        }

    def require(self, user, permission_code, organization_id=None, *, surface="BACKEND"):
        if surface not in {"BACKEND", "SCREEN"}:
            _failure(422, "VALIDATION_FAILED", "未知使用界面。")
        if permission_code not in PERMISSION_CODES:
            _failure(403, "FUNCTION_FORBIDDEN", "未知功能动作，已拒绝访问。")
        if organization_id is not None:
            self._scope(
                user,
                organization_id,
                read_only=permission_code.endswith(":read") or permission_code.startswith("surface."),
            )
        elif (
            not user.organization_scopes
            and SystemRole.PLATFORM_SUPER_ADMIN not in user.roles
            and not (permission_code.endswith(":read") or permission_code.startswith("surface."))
        ):
            _failure(403, "SCOPE_FORBIDDEN", "全局只读范围不能执行写操作。")
        result = self.effective(user, organization_id, surface=surface)
        if result["surface_mode"] == "INSURER_SCREEN":
            _failure(403, "INSURER_SCREEN_ONLY", "该账号只能查看保险大屏。")
        if surface == "BACKEND" and result["surface_mode"] == "SCREEN_ONLY":
            _failure(403, "SCREEN_ONLY", "该账号仅可访问只读大屏。")
        surface_code = "surface.screen.access" if surface == "SCREEN" else "surface.backend.access"
        if surface_code not in result["effective_permissions"]:
            _failure(403, "FUNCTION_FORBIDDEN", "当前账号不能进入此使用界面。")
        if permission_code not in result["effective_permissions"]:
            _failure(403, "FUNCTION_FORBIDDEN", "当前人员没有该项功能权限。")
        return result

    def _managed_target(self, actor_id, target, organization_id):
        actor = self._manager(actor_id, organization_id)
        state = self.store.read(target.user_id, organization_id, actor_id=actor_id)
        linked = state.get("linked_company_member") is True
        if SystemRole.PLATFORM_SUPER_ADMIN not in actor.roles and (
            (organization_id not in target.organization_scopes and not linked)
            or SystemRole.PLATFORM_SUPER_ADMIN in target.roles
        ):
            _failure(403, "ROLE_FORBIDDEN", "不能管理其他公司或平台最高人员。")
        if not linked:
            self._scope(target, organization_id, read_only=True)
        return actor, state

    def get(self, actor_id, target_user_id, organization_id):
        target = self._user(target_user_id)
        _, state = self._managed_target(actor_id, target, organization_id)
        return self._project(target, state)

    def replace(
        self,
        actor_id,
        target_user_id,
        organization_id,
        *,
        expected_version,
        grants=None,
        allow=None,
        deny=None,
        surface_mode="BACKEND_AND_SCREEN",
        reason,
        command_id,
    ):
        target = self._user(target_user_id)
        actor, _ = self._managed_target(actor_id, target, organization_id)
        if (
            surface_mode not in SURFACE_MODES
            or not isinstance(expected_version, int)
            or isinstance(expected_version, bool)
            or expected_version < 0
        ):
            _failure(422, "VALIDATION_FAILED", "权限版本或使用界面不合法。")
        try:
            UUID(str(command_id))
        except (ValueError, TypeError, AttributeError):
            _failure(422, "VALIDATION_FAILED", "权限命令编号须为UUID。")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2000:
            _failure(422, "VALIDATION_FAILED", "权限变更须填写原因。")
        if grants is not None and (allow is not None or deny is not None):
            _failure(422, "VALIDATION_FAILED", "仅提交一种权限覆盖格式。")
        if grants is None:
            grants = [{"permission_code": code, "allowed": True} for code in allow or []]
            grants += [{"permission_code": code, "allowed": False} for code in deny or []]
        if not isinstance(grants, list) or len(grants) > len(PERMISSION_CODES):
            _failure(422, "VALIDATION_FAILED", "权限覆盖清单不合法。")
        seen = set()
        for grant in grants:
            if (
                not isinstance(grant, dict)
                or set(grant) != {"permission_code", "allowed"}
                or not isinstance(grant["allowed"], bool)
                or grant["permission_code"] not in PERMISSION_CODES
                or grant["permission_code"] in NON_DELEGABLE
                or grant["permission_code"] in seen
            ):
                _failure(422, "VALIDATION_FAILED", "权限项未知、重复或不可委派。")
            if (
                grant["permission_code"] in PLATFORM_ONLY
                and SystemRole.PLATFORM_SUPER_ADMIN not in actor.roles
            ):
                _failure(403, "ROLE_FORBIDDEN", "该功能仅平台最高管理员可分配。")
            seen.add(grant["permission_code"])
        result = self.store.replace(
            target_user_id,
            organization_id,
            actor_id=actor_id,
            expected_version=expected_version,
            grants=sorted(grants, key=lambda g: g["permission_code"]),
            surface_mode=surface_mode,
            reason=reason.strip(),
            command_id=str(command_id),
            at=self.clock(),
        )
        return self._project(target, result)

    def list_company_users(self, actor_id, organization_id, *, limit=50, cursor=None):
        actor = self._manager(actor_id, organization_id)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            _failure(422, "VALIDATION_FAILED", "每页人数应为1到200。")
        after = None
        if cursor:
            try:
                value = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
                if (
                    value["organization_id"] != organization_id
                    or value["actor_id"] != actor_id
                    or value["actor_version"] != actor.version
                ):
                    raise ValueError()
                after = str(value["after_user_id"])
                if not after or len(after) > 128:
                    raise ValueError()
                if isinstance(self.store, PostgresFunctionPermissionStore):
                    after = str(UUID(after))
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                _failure(422, "CURSOR_INVALID", "人员列表游标已失效，请重新加载。")
        if isinstance(self.store, PostgresFunctionPermissionStore):
            rows = self.store.list_company_users(organization_id, after, limit + 1, actor_id=actor_id)
        else:
            users = getattr(self.repository, "_users", getattr(self.repository, "users", {})).values()
            rows = []
            for user in users:
                user = effective_user(user, self.clock())
                if organization_id in user.organization_scopes and (after is None or user.user_id > after):
                    rows.append(
                        {
                            "user_id": user.user_id,
                            "display_name": user.display_name,
                            "status": user.status.value,
                            "user_version": user.version,
                            **self.store.read(user.user_id, organization_id, actor_id=actor_id),
                        }
                    )
            rows = sorted(rows, key=lambda row: row["user_id"])[: limit + 1]
        has_more = len(rows) > limit
        items = []
        for row in rows[:limit]:
            items.append(self._project(self._user(row["user_id"]), row))
        next_cursor = None
        if has_more:
            payload = {
                "organization_id": organization_id,
                "actor_id": actor_id,
                "actor_version": actor.version,
                "after_user_id": items[-1]["user_id"],
            }
            next_cursor = (
                base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode())
                .decode()
                .rstrip("=")
            )
        return {"items": items, "has_more": has_more, "next_cursor": next_cursor}

    def list_company_permission_owners(self, actor_id, organization_id):
        self._manager(actor_id, organization_id)
        rows = self.store.list_owners(organization_id, actor_id=actor_id)
        return {"items": [{**row, "display_name": self._user(row["user_id"]).display_name} for row in rows]}

    def set_company_permission_owner(
        self, actor_id, target_user_id, organization_id, *, expected_version, state, reason, command_id
    ):
        target = self._user(target_user_id)
        actor = self._manager(actor_id, organization_id)
        if state == "ACTIVE" and (
            target.status is not UserStatus.ACTIVE or organization_id not in target.organization_scopes
        ):
            _failure(422, "OWNER_TARGET_NOT_ELIGIBLE", "接任人员须为当前公司的有效人员。")
        if state == "ACTIVE" and not self._mfa_ok(target):
            _failure(409, "MFA_ENROLLMENT_REQUIRED", "请先完成该人员的安全登记，再设为公司超级管理员。")
        if state == "ACTIVE":
            settings = self.store.read(target_user_id, organization_id, actor_id=actor_id)
            if settings["surface_mode"] == "SCREEN_ONLY" or any(
                g["permission_code"] == "surface.backend.access" and not g["allowed"]
                for g in settings["grants"]
            ):
                _failure(409, "OWNER_REQUIRES_BACKEND", "请先开放该人员后台使用面，再设为公司超级管理员。")
        if (
            state not in {"ACTIVE", "REVOKED"}
            or not isinstance(expected_version, int)
            or isinstance(expected_version, bool)
            or expected_version < 0
        ):
            _failure(422, "VALIDATION_FAILED", "负责人状态或版本不合法。")
        try:
            UUID(str(command_id))
        except (ValueError, TypeError, AttributeError):
            _failure(422, "VALIDATION_FAILED", "任命命令编号须为UUID。")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2000:
            _failure(422, "VALIDATION_FAILED", "任命或撤销须填写原因。")

        def eligible(identifier):
            user = self._user(identifier)
            return (
                user.status is UserStatus.ACTIVE
                and self._mfa_ok(user)
                and organization_id in user.organization_scopes
            )

        return self.store.set_owner(
            target_user_id,
            organization_id,
            actor_id=actor_id,
            expected_version=expected_version,
            state=state,
            reason=reason.strip(),
            command_id=str(command_id),
            at=self.clock(),
            authorize=lambda: self._manager(actor_id, organization_id),
            eligible=eligible,
            allow_last=SystemRole.PLATFORM_SUPER_ADMIN in actor.roles,
        )

    def is_company_permission_owner(self, user_id, organization_id):
        user = self._user(user_id)
        return (
            user.status is UserStatus.ACTIVE
            and self._mfa_ok(user)
            and organization_id in user.organization_scopes
            and self.store.is_company_owner(user_id, organization_id)
        )
