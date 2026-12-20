"""后台调果园球机：下指令、查结果（表和库函数见迁移 149）。

能调的人和登记相机、加视角的人一样（camera_registry._field：“修改单元”，并对这块地所在基地有写权限）；
保险公司账号不是公司成员，调不了。指令有效期 90 秒；一台盒子同时只有一条进行中的指令；
同一台球机别人 5 分钟内发过指令、最后一条又不是“结束”，就算被占用。
指令里只有相机、预置位、动作、方向、步子，不带相机地址和密码。"""

from typing import Literal
from uuid import UUID

import psycopg
from pydantic import Field, model_validator

from . import camera_registry, camera_section
from . import models as m
from .repository import fail

ACTIVE = ("PENDING", "RESERVED", "SENT")
OCCUPY_WINDOW = "5 minutes"

# 原因码 → (HTTP 状态, 中文提示)
REJECTED = {
    "CAMERA_PTZ_NOT_PTZ": (422, "只有球机能调整方向"),
    "CAMERA_PTZ_CAMERA_INVALID": (422, "请选择在用的球机"),
    "CAMERA_PTZ_VIEW_INVALID": (422, "这个预置位没有对着这块地的在用视角"),
    "CAMERA_PTZ_BOX_OFFLINE": (409, "盒子不在线，请检查盒子电源和网络"),
    "CAMERA_PTZ_NOT_SUPPORTED": (409, "盒子程序还不支持后台调整，请先升级盒子"),
    "CAMERA_PTZ_OCCUPIED": (409, "别人正在调这台球机，请稍后再试"),
    "CAMERA_PTZ_BUSY": (409, "盒子正在执行上一条指令，请稍后再试"),
}
BOX_STATE = {"OFFLINE": "CAMERA_PTZ_BOX_OFFLINE", "UNSUPPORTED": "CAMERA_PTZ_NOT_SUPPORTED"}


def _reject(code):
    status, message = REJECTED[code]
    fail(code, message, status)


class PtzCreate(m.Command):
    camera_id: UUID
    preset_no: int = Field(strict=True, ge=1, le=300)
    action: Literal["GOTO", "STEP", "SAVE", "END"]
    direction: Literal["LEFT", "RIGHT", "UP", "DOWN", "ZOOM_IN", "ZOOM_OUT"] | None = None
    step: Literal["SMALL", "LARGE"] | None = None

    @model_validator(mode="after")
    def step_only(self):
        stepping = self.action == "STEP"
        if stepping != (self.direction is not None) or stepping != (self.step is not None):
            raise ValueError("只有挪动一步时才带方向和步子，而且两个都要有")
        return self


def occupiers(tx, camera_ids) -> dict[str, str]:
    """{相机编号: 占用人显示名}：别人 5 分钟内对这台相机发过指令、他最后一条不是 END。"""
    if not camera_ids:
        return {}
    rows = tx.all(
        f"""SELECT x.camera_id,u.display_name FROM (
            SELECT DISTINCT ON (camera_id,requested_by) camera_id,requested_by,action,created_at
            FROM farm.camera_ptz_commands WHERE organization_id=%s AND camera_id=ANY(%s::uuid[])
            AND requested_by<>%s AND created_at>clock_timestamp()-interval '{OCCUPY_WINDOW}'
            ORDER BY camera_id,requested_by,created_at DESC) x
        JOIN farm.business_users u ON u.user_id=x.requested_by
        WHERE x.action<>'END' ORDER BY x.created_at""",
        (tx.org, [str(c) for c in camera_ids], tx.actor),
    )
    return {str(row["camera_id"]): row["display_name"] for row in rows}  # 几个人都占着时取最近的


def _position(row):
    values = [row[key] for key in camera_section.POSITION]
    return None if all(value is None for value in values) else camera_section._numbers(*values)


def _read(tx, unit_id, request_id):
    """进行中的指令到点显示为 EXPIRED（只是显示，不写库）；条件和触发器、清扫一样，
    SENT 多留 10 秒等回报（这 10 秒里存预置位的回报还会生效，下单也还算盒子忙）。"""
    row = tx.one(
        """SELECT c.request_id,c.action,c.error_code,c.pan_deg,c.tilt_deg,c.zoom,c.expires_at,
            CASE WHEN (c.status IN ('PENDING','RESERVED') AND c.expires_at<=clock_timestamp())
                OR (c.status='SENT' AND c.expires_at+interval '10 seconds'<=clock_timestamp())
                THEN 'EXPIRED' ELSE c.status END AS status,
            p.asset_id,p.captured_at
        FROM farm.camera_ptz_commands c
        LEFT JOIN farm.camera_ptz_previews p ON p.organization_id=c.organization_id
            AND p.request_id=c.request_id AND p.state='DONE'
        WHERE c.organization_id=%s AND c.unit_id=%s AND c.request_id=%s""",
        (tx.org, unit_id, request_id),
    )
    if not row:
        fail()
    return {
        "request_id": row["request_id"],
        "action": row["action"],
        "status": row["status"],
        "error_code": row["error_code"],
        "position": _position(row),
        "preview": (
            {"asset_id": row["asset_id"], "captured_at": row["captured_at"]} if row["asset_id"] else None
        ),
        "expires_at": row["expires_at"],
    }


def _insert(tx, unit_id, camera, body):
    try:
        tx.execute(
            """INSERT INTO farm.camera_ptz_commands(request_id,organization_id,gateway_id,camera_id,unit_id,
            preset_no,action,direction,step,requested_by,expires_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+interval '90 seconds')""",
            (body.client_command_id, tx.org, camera["gateway_id"], body.camera_id, unit_id, body.preset_no,
             body.action, body.direction, body.step, tx.actor),
        )
    except psycopg.errors.UniqueViolation as error:
        if error.diag.constraint_name == "camera_ptz_commands_one_active_per_gateway":
            _reject("CAMERA_PTZ_BUSY")
        fail("COMMAND_PAYLOAD_CONFLICT", "相同命令编号包含不同内容", 409)
    except psycopg.errors.CheckViolation as error:
        if (error.diag.message_primary or "") == "HUAI_REASON:CAMERA_PTZ_CAMERA_INVALID":
            _reject("CAMERA_PTZ_CAMERA_INVALID")
        raise


def create(tx, unit_id: UUID, body: PtzCreate) -> dict:
    unit = camera_registry._field(tx, unit_id)

    def apply():
        camera = tx.one(
            "SELECT gateway_id,kind,status FROM farm.cameras "
            "WHERE organization_id=%s AND station_id=%s AND camera_id=%s",
            (tx.org, unit["station_id"], body.camera_id),
        )
        if not camera:
            fail()
        if camera["kind"] != "PTZ":
            _reject("CAMERA_PTZ_NOT_PTZ")
        if camera["status"] != "ACTIVE":
            _reject("CAMERA_PTZ_CAMERA_INVALID")
        view = tx.one(
            """SELECT unit_id,active FROM farm.camera_views WHERE organization_id=%s AND camera_id=%s
            AND preset_no=%s ORDER BY created_at DESC,view_id DESC LIMIT 1""",
            (tx.org, body.camera_id, body.preset_no),
        )
        if not view or not view["active"] or str(view["unit_id"]) != str(unit_id):
            _reject("CAMERA_PTZ_VIEW_INVALID")
        gateway = camera["gateway_id"]
        # 按盒子串行：清扫、判断占用和插入之间不让别人插队
        tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"camera-ptz:{gateway}",))
        # 到点的改成 EXPIRED；条件和触发器 camera_ptz_commands_guard 一样（SENT 多留 10 秒等回报）
        tx.execute(
            """UPDATE farm.camera_ptz_commands SET status='EXPIRED' WHERE organization_id=%s AND gateway_id=%s
            AND ((status IN ('PENDING','RESERVED') AND expires_at<=clock_timestamp())
                OR (status='SENT' AND expires_at+interval '10 seconds'<=clock_timestamp()))""",
            (tx.org, gateway),
        )
        try:
            state = tx.one("SELECT farm.camera_ptz_box_state(%s) AS state", (gateway,))["state"]
        except psycopg.errors.RaiseException as error:
            # 盒子已不在本公司名下（相机行还在）：当作不在线，不报 500
            if error.diag.message_primary == "HUAI_REASON:RESOURCE_NOT_FOUND":
                _reject("CAMERA_PTZ_BOX_OFFLINE")
            raise
        if state != "READY":
            _reject(BOX_STATE[state])
        if occupiers(tx, [body.camera_id]):
            _reject("CAMERA_PTZ_OCCUPIED")
        if tx.one(
            "SELECT 1 AS found FROM farm.camera_ptz_commands WHERE organization_id=%s AND gateway_id=%s "
            "AND status IN ('PENDING','RESERVED','SENT') LIMIT 1",
            (tx.org, gateway),
        ):
            _reject("CAMERA_PTZ_BUSY")
        _insert(tx, unit_id, camera, body)
        return _read(tx, unit_id, body.client_command_id)

    return camera_registry._command(tx, f"camera-ptz:{unit_id}", body, apply)


def get(tx, unit_id: UUID, request_id: UUID) -> dict:
    camera_section._field(tx, unit_id)
    return _read(tx, unit_id, request_id)
