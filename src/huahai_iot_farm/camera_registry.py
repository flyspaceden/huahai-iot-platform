"""果园摄像头登记写入：相机、视角、样本树、拍照计划（表和核对触发器见迁移 120）。

都从一块地（unit_type='FIELD'）进来：要“修改单元”权限、看得到这块地；相机和盒子必须在这块地的基地。
平台不收也不存相机密码：请求体多出来的字段一律 422。"""

from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from pydantic import Field, model_validator

from . import media
from . import models as m
from . import pond_map_service as maps
from .repository import FarmError, fail

BEIJING = timezone(timedelta(hours=8))

Hour = Annotated[int, Field(strict=True, ge=0, le=23)]
Minute = Annotated[int, Field(strict=True, ge=0, le=1439)]
MIN_GAP = 10  # 分钟；和迁移 160 的触发器、网页一样
ClockTime = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
Model = Annotated[str, Field(min_length=1, max_length=64)]
Name = Annotated[str, Field(min_length=1, max_length=40)]
Note = Annotated[str, Field(max_length=200)]
Version = Annotated[int, Field(strict=True, ge=1)]


class CameraCreate(m.Command):
    gateway_id: UUID
    slot_no: int = Field(strict=True, ge=1, le=4)
    kind: Literal["BULLET", "PTZ"]
    model: Model
    lan_address: IPv4Address


class CameraUpdate(m.Command):
    expected_version: Version
    model: Model
    lan_address: IPv4Address
    status: Literal["ACTIVE", "REMOVED"]


class ViewCreate(m.Command):
    camera_id: UUID
    preset_no: int | None = Field(default=None, strict=True, ge=1, le=300)
    purpose: Literal["PANORAMA", "TREE"]
    sample_tree_id: UUID | None = None
    name: Name
    active: bool = Field(default=True, strict=True)

    @model_validator(mode="after")
    def tree_matches_purpose(self):
        if (self.purpose == "TREE") != (self.sample_tree_id is not None):
            raise ValueError("拍样本树的视角要选样本树，全景不选")
        return self


class TreeCreate(m.Command):
    code: str = Field(pattern=r"^S[0-9]{2,3}$")
    name: Name
    note: Note = ""
    location_asset_id: UUID | None = None


class TreeUpdate(m.Command):
    expected_version: Version
    name: Name
    note: Note
    location_asset_id: UUID | None
    status: Literal["ACTIVE", "INACTIVE"]


class ScheduleSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    # 当天第几分钟（8:15 = 495）；旧版网页改的是 capture_hours、ai_hours，分钟原样带回
    capture_minutes: list[Minute] | None = Field(default=None, max_length=48)
    ai_minutes: list[Minute] = Field(default=[], max_length=48)
    capture_hours: list[Hour] | None = Field(default=None, max_length=24)
    ai_hours: list[Hour] = Field(default=[], max_length=24)
    # 每天日出、日落各拍一次（迁移 161）；旧版网页不带，留着原来的
    at_sunrise: bool | None = None
    at_sunset: bool | None = None
    night_start: ClockTime
    night_end: ClockTime

    @model_validator(mode="after")
    def times_fit(self):
        times, ai = self.times()
        if not times and not (self.at_sunrise or self.at_sunset):
            raise ValueError("至少要有一个拍照时间")
        if not set(ai) <= set(times):
            raise ValueError("AI 轮次只能从拍照轮次里选")
        if any(later - at < MIN_GAP for at, later in zip(times, [*times[1:], *(at + 1440 for at in times[:1])], strict=True)):
            raise ValueError("两个拍照时间至少隔 10 分钟")
        return self

    def times(self) -> tuple[list[int], list[int]]:
        """(拍照时间, 交给 AI 的时间)，去重、从早到晚。"""
        times, ai = set(self.capture_minutes or []), set(self.ai_minutes)
        if self.capture_hours is not None:  # 旧版网页：整点照它改的，非整点的留着
            times = {m for m in times if m % 60} | {h * 60 for h in self.capture_hours}
            ai = {m for m in ai if m % 60} | {h * 60 for h in self.ai_hours}
        return sorted(times), sorted(ai)


class CaptureNow(m.Command):
    capture_now: Literal[True]


CAMERA = "camera_id,slot_no,kind,model,host(lan_address) AS lan_address,status,version"
TREE = "tree_id,code,name,note,location_asset_id,status,version"
SCHEDULE = (
    "capture_minutes,ai_minutes,capture_hours,ai_hours,to_char(night_start,'HH24:MI') AS night_start,"
    "to_char(night_end,'HH24:MI') AS night_end,version,at_sunrise,at_sunset"
)
VIEW_KEYS = ("view_id", "camera_id", "camera_no", "preset_no", "purpose", "sample_tree_id", "name", "active")

# 拍照时间、马上拍一次：原因码 → (HTTP 状态, 中文提示)
CAPTURE_REJECTED = {
    "CAMERA_TIMES_NOT_SUPPORTED": (409, "盒子程序还不支持，请先升级盒子"),
    "CAMERA_SUN_NO_LOCATION": (422, "这个基地还没填位置，算不出日出日落"),
    "CAMERA_CAPTURE_BOX_OFFLINE": (409, "盒子不在线，请检查盒子电源和网络"),
    "CAMERA_CAPTURE_TOO_SOON": (409, "刚拍过，3 分钟后再试"),
    "CAMERA_CAPTURE_NO_VIEW": (422, "这台盒子还没有视角，请先添加"),
}
# 唯一约束 → 409
TAKEN = {
    "cameras_active_slot_uq": ("CAMERA_SLOT_TAKEN", "这台盒子的这个编号已有在用的相机"),
    "sample_trees_code_key": ("SAMPLE_TREE_CODE_TAKEN", "这块地已有这个编号的样本树"),
}
# 迁移 120 触发器的 HUAI_REASON:<码> → 422
REJECTED = {
    "CAMERA_GATEWAY_INVALID": "盒子不在这个基地",
    "SAMPLE_TREE_UNIT_NOT_FIELD": "只有地块才能登记样本树",
    "CAMERA_VIEW_CAMERA_INVALID": "请选择在用的相机",
    "CAMERA_VIEW_PRESET_INVALID": "球机要填预置位，枪机不填",
    "CAMERA_VIEW_UNIT_INVALID": "相机和地块不在同一个基地",
    "CAMERA_VIEW_TREE_INVALID": "请选择这块地在用的样本树",
}


def _reject(code):
    fail(code, REJECTED[code], 422)


def _write(tx, sql, params):
    """写一行并返回；把认得的唯一约束和触发器报错换成接口原因码，其余原样抛出。"""
    try:
        return tx.one(sql, params)
    except psycopg.errors.UniqueViolation as error:
        if error.diag.constraint_name in TAKEN:
            fail(*TAKEN[error.diag.constraint_name], 409)
        raise
    except psycopg.errors.CheckViolation as error:
        code = (error.diag.message_primary or "").removeprefix("HUAI_REASON:")
        if code in REJECTED:
            _reject(code)
        raise


def _field(tx, unit_id):
    """核对权限、范围和地块，返回锁住的单元。回执重放之前也会走到，撤权后不能借旧回执读取。"""
    maps.write_member(tx)
    tx.require("structure.unit.update")
    unit = tx.resource("unit", unit_id, lock=True)
    if unit["unit_type"] != "FIELD":
        fail("VALIDATION_FAILED", "只有地块才能登记摄像头", 422)
    maps.station(tx, unit["station_id"], write=True)
    return unit


def _gateway(tx, unit, gateway_id):
    if not tx.one(
        "SELECT 1 AS found FROM farm.camera_station_gateways(%s) WHERE gateway_id=%s",
        (unit["station_id"], gateway_id),
    ):
        fail()


def _camera(tx, unit, camera_id):
    row = tx.one(
        f"SELECT {CAMERA} FROM farm.cameras "
        "WHERE organization_id=%s AND station_id=%s AND camera_id=%s FOR UPDATE",
        (tx.org, unit["station_id"], camera_id),
    )
    if not row:
        fail()
    return row


def _view_free(tx, unit_id, body):
    """这个视角现在对着别的地块时，要也看得到那块地才能改派或停用；拒绝时不说是哪块地。"""
    current = tx.one(
        """SELECT unit_id FROM farm.camera_views WHERE organization_id=%s AND camera_id=%s
        AND preset_no IS NOT DISTINCT FROM %s ORDER BY created_at DESC,view_id DESC LIMIT 1""",
        (tx.org, body.camera_id, body.preset_no),
    )
    if not current or str(current["unit_id"]) == str(unit_id):
        return
    try:
        tx.resource("unit", current["unit_id"])
    except FarmError as error:
        if error.status not in {403, 404}:
            raise
        fail("CAMERA_VIEW_TAKEN", "这个视角已用在你看不到的地块，请联系管理员调整", 409)


def _location(tx, asset_id, current=None):
    """位置照片换了才核对：要是样本树照片，而且本人看得到，免得凭编号挂上别的地块的照片。"""
    if asset_id is None or str(asset_id) == str(current):
        return
    if not tx.one(
        "SELECT 1 AS found FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s "
        "AND upload_state='VERIFIED' AND upload_purpose='SAMPLE_TREE_PHOTO'",
        (tx.org, asset_id),
    ):
        fail("SAMPLE_TREE_PHOTO_INVALID", "位置照片无效，请重新上传", 422)
    try:
        media.asset_access(tx, asset_id)
    except FarmError as error:
        if error.status not in {403, 404}:
            raise
        fail("SAMPLE_TREE_PHOTO_INVALID", "位置照片无效，请重新上传", 422)


def _version(current, expected):
    if current != expected:
        fail("VERSION_CONFLICT", "内容已有新版本，请重新读取后核对", 409)


def _command(tx, route, body, apply):
    response = tx.command(route, body, apply)
    return {key: value for key, value in response.items() if key not in {"receipt_id", "replayed"}}


def create_camera(tx, unit_id: UUID, body: CameraCreate) -> dict:
    unit = _field(tx, unit_id)
    _gateway(tx, unit, body.gateway_id)

    def apply():
        return _write(
            tx,
            f"""INSERT INTO farm.cameras(organization_id,station_id,gateway_id,slot_no,kind,model,lan_address,
            created_by,updated_by) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {CAMERA}""",
            (tx.org, unit["station_id"], body.gateway_id, body.slot_no, body.kind, body.model,
             str(body.lan_address), tx.actor, tx.actor),
        )

    return _command(tx, f"camera-create:{unit_id}", body, apply)


def update_camera(tx, unit_id: UUID, camera_id: UUID, body: CameraUpdate) -> dict:
    unit = _field(tx, unit_id)
    before = _camera(tx, unit, camera_id)

    def apply():
        _version(before["version"], body.expected_version)
        if before["status"] == "REMOVED" and body.status == "ACTIVE":
            fail("CAMERA_REMOVED", "相机已拆除，不能改回在用，请重新登记", 422)
        return _write(
            tx,
            f"""UPDATE farm.cameras SET model=%s,lan_address=%s,status=%s,
            removed_at=CASE WHEN %s='REMOVED' THEN coalesce(removed_at,clock_timestamp()) END,
            version=version+1,updated_by=%s,updated_at=clock_timestamp()
            WHERE organization_id=%s AND camera_id=%s RETURNING {CAMERA}""",
            (body.model, str(body.lan_address), body.status, body.status, tx.actor, tx.org, camera_id),
        )

    return _command(tx, f"camera-update:{unit_id}:{camera_id}", body, apply)


def add_view(tx, unit_id: UUID, body: ViewCreate) -> dict:
    unit = _field(tx, unit_id)
    camera = _camera(tx, unit, body.camera_id)

    def apply():
        if camera["status"] != "ACTIVE":
            _reject("CAMERA_VIEW_CAMERA_INVALID")
        _view_free(tx, unit_id, body)
        # 停用视角时不要求样本树在用，否则先停用了树，盒子还会继续拍它的特写
        if body.sample_tree_id is not None and not tx.one(
            "SELECT 1 AS found FROM farm.sample_trees WHERE organization_id=%s AND unit_id=%s AND tree_id=%s "
            "AND (status='ACTIVE' OR NOT %s)",
            (tx.org, unit_id, body.sample_tree_id, body.active),
        ):
            _reject("CAMERA_VIEW_TREE_INVALID")
        row = _write(
            tx,
            """INSERT INTO farm.camera_views(organization_id,camera_id,preset_no,unit_id,purpose,
            sample_tree_id,name,active,created_by) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (tx.org, body.camera_id, body.preset_no, unit_id, body.purpose, body.sample_tree_id,
             body.name, body.active, tx.actor),
        )
        row["camera_no"] = camera["slot_no"]
        return {key: row[key] for key in VIEW_KEYS}

    return _command(tx, f"camera-view:{unit_id}", body, apply)


def create_tree(tx, unit_id: UUID, body: TreeCreate) -> dict:
    _field(tx, unit_id)

    def apply():
        _location(tx, body.location_asset_id)
        return _write(
            tx,
            f"""INSERT INTO farm.sample_trees(organization_id,unit_id,code,name,note,location_asset_id,
            created_by,updated_by) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {TREE}""",
            (tx.org, unit_id, body.code, body.name, body.note, body.location_asset_id, tx.actor, tx.actor),
        )

    return _command(tx, f"sample-tree-create:{unit_id}", body, apply)


def update_tree(tx, unit_id: UUID, tree_id: UUID, body: TreeUpdate) -> dict:
    _field(tx, unit_id)
    before = tx.one(
        "SELECT version,location_asset_id FROM farm.sample_trees "
        "WHERE organization_id=%s AND unit_id=%s AND tree_id=%s FOR UPDATE",
        (tx.org, unit_id, tree_id),
    )
    if not before:
        fail()

    def apply():
        _version(before["version"], body.expected_version)
        _location(tx, body.location_asset_id, before["location_asset_id"])
        return _write(
            tx,
            f"""UPDATE farm.sample_trees SET name=%s,note=%s,location_asset_id=%s,status=%s,
            version=version+1,updated_by=%s,updated_at=clock_timestamp()
            WHERE organization_id=%s AND tree_id=%s RETURNING {TREE}""",
            (body.name, body.note, body.location_asset_id, body.status, tx.actor, tx.org, tree_id),
        )

    return _command(tx, f"sample-tree-update:{unit_id}:{tree_id}", body, apply)


def box_times(tx, gateway_id) -> dict:
    """{"online":…, "supported":…}：盒子在不在线、程序支不支持拍照时间到分钟（迁移 160）。"""
    return tx.one("SELECT farm.camera_box_times(%s) AS state", (gateway_id,))["state"]


def sun_times(tx, gateway_id, day) -> dict | None:
    """那天日出、日落是北京时间第几分钟；基地没填位置时为 None（迁移 161）。"""
    sun = tx.one("SELECT sunrise,sunset FROM farm.camera_sun_times(%s,%s)", (gateway_id, day))
    return dict(sun) if sun and sun["sunrise"] is not None else None


def _reject_capture(code):
    status, message = CAPTURE_REJECTED[code]
    fail(code, message, status)


def capture_now(tx, unit_id: UUID, gateway_id: UUID, body: CaptureNow) -> dict:
    """马上拍一次：这台盒子的全部视角拍一轮。盒子 1 分钟内来取，拍完自己传。"""
    unit = _field(tx, unit_id)
    _gateway(tx, unit, gateway_id)

    def apply():
        state = box_times(tx, gateway_id)
        if not state["online"]:
            _reject_capture("CAMERA_CAPTURE_BOX_OFFLINE")
        if not state["supported"]:
            _reject_capture("CAMERA_TIMES_NOT_SUPPORTED")
        try:
            return tx.one("SELECT farm.camera_capture_now(%s,%s) AS scheduled_at", (gateway_id, tx.actor))
        except psycopg.errors.CheckViolation as error:
            code = (error.diag.message_primary or "").removeprefix("HUAI_REASON:")
            if code in CAPTURE_REJECTED:
                _reject_capture(code)
            raise

    return _command(tx, f"camera-capture-now:{unit_id}:{gateway_id}", body, apply)


def save_schedule(tx, unit_id: UUID, gateway_id: UUID, body: ScheduleSave) -> dict:
    unit = _field(tx, unit_id)
    _gateway(tx, unit, gateway_id)

    def apply():
        before = tx.one(
            "SELECT version,at_sunrise,at_sunset FROM farm.camera_schedules WHERE organization_id=%s AND gateway_id=%s FOR UPDATE",
            (tx.org, gateway_id),
        )
        _version(before["version"] if before else 0, body.expected_version)
        times, ai = body.times()
        kept = before or {"at_sunrise": False, "at_sunset": False}
        sunrise = kept["at_sunrise"] if body.at_sunrise is None else body.at_sunrise
        sunset = kept["at_sunset"] if body.at_sunset is None else body.at_sunset
        # 已经开着的不再拦：盒子退回旧程序、基地位置被清掉时，别的设置还能改
        added = (sunrise and not kept["at_sunrise"]) or (sunset and not kept["at_sunset"])
        if (added or any(at % 60 for at in times)) and not box_times(tx, gateway_id)["supported"]:
            _reject_capture("CAMERA_TIMES_NOT_SUPPORTED")
        if (added or not times) and not sun_times(tx, gateway_id, datetime.now(BEIJING).date()):
            _reject_capture("CAMERA_SUN_NO_LOCATION")
        values = (times, ai, body.night_start, body.night_end, sunrise, sunset, tx.actor)
        if before:
            return _write(
                tx,
                f"""UPDATE farm.camera_schedules SET capture_minutes=%s,ai_minutes=%s,night_start=%s,night_end=%s,
                at_sunrise=%s,at_sunset=%s,updated_by=%s,updated_at=clock_timestamp(),version=version+1
                WHERE organization_id=%s AND gateway_id=%s RETURNING {SCHEDULE}""",
                (*values, tx.org, gateway_id),
            )
        return _write(
            tx,
            f"""INSERT INTO farm.camera_schedules(capture_minutes,ai_minutes,night_start,night_end,at_sunrise,at_sunset,updated_by,
            organization_id,gateway_id) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {SCHEDULE}""",
            (*values, tx.org, gateway_id),
        )

    return _command(tx, f"camera-schedule:{unit_id}:{gateway_id}", body, apply)
