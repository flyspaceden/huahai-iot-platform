"""把换盒、取下以后的设置存到盒子上（按差额）。

登记和存设置在两个数据库连接上，都要同一把公司锁，所以分两段：先在农事事务里核人、核范围、读差额，
事务结束后再由后台连接保存。存不上不回滚登记，只说明原因，之后可以再发。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError

from huahai_iot.sensor_configuration import ConfigurationError
from huahai_iot_admin.metadata_repository import MetadataRepositoryError

from . import collection_repository as repo
from .collection_models import BASE_BOX_WEATHER_ONLY
from .repository import fail

logger = logging.getLogger(__name__)

BUSY = "盒子正忙，请稍后再发一次。"
NO_RIGHT = "没有权限存盒子设置，请联系公司负责人。"
TOO_OFTEN = "这台盒子的探头读得太勤，请把间隔调长后再发。"
TOO_MANY = "这台盒子接的探头太多，装不下了。"
MODEL = "这只探头的型号对不上，请联系平台处理。"
PLACE = "盒子现在不在塘或地块上，装好后再发。"
PORTS = "盒子的接口和设置对不上，请联系平台处理。"
UNPROVEN = "有探头的安装记录待核对，请先核对再发。"
CHANGED = "换盒记录已经变了，请刷新后再看。"
FAILED = "设置没存上，请稍后再发；一直不行请联系平台。"
RETRY = {"CONFIG_VERSION_CONFLICT", "SERIALIZATION_CONFLICT", "BOX_CHANGE_MISMATCH", "BOX_CHANGE_STALE"}
REASONS = {
    "CONFIG_VERSION_CONFLICT": BUSY,
    "SERIALIZATION_CONFLICT": BUSY,
    "BOX_CHANGE_MISMATCH": BUSY,
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": BUSY,
    "BOX_CHANGE_STALE": CHANGED,
    "SAMPLING_INTERVAL_BELOW_PROFILE": TOO_OFTEN,
    "BUS_CAPACITY_EXCEEDED": TOO_OFTEN,
    "MESSAGE_CAPACITY_EXCEEDED": "这台盒子上传的读数太多，请把间隔调长后再发。",
    "MODBUS_ADDRESS_CONFLICT": "同一路上已经有这个地址的探头，请先改地址。",
    "DEVICE_CAPACITY_EXCEEDED": TOO_MANY,
    "CHANNEL_CAPACITY_EXCEEDED": TOO_MANY,
    "CONFIG_SIZE_EXCEEDED": TOO_MANY,
    "DEVICE_PROFILE_NOT_VERIFIED": "盒子还没上过线，上线后再发。",
    "COLLECTION_PLAN_TARGET_CHANGED": "探头接的那一路改过通信参数，请先更正换盒记录。",
    "COLLECTION_POINT_CONFLICT": "这只探头还记在别的塘或地块，请联系平台处理。",
    "COLLECTION_TARGET_INACTIVE": "这口塘或地块已经停用，请先恢复。",
    "GATEWAY_REVOKED_IMMUTABLE": "盒子已经报废，不能再发设置。",
    "GATEWAY_MOVE_REQUIRES_MIGRATION": "盒子的归属改过，请联系平台处理。",
    "CONFIG_GATEWAY_BINDING_CHANGED": "盒子的归属改过，请联系平台处理。",
    "BASE_BOX_WEATHER_ONLY": BASE_BOX_WEATHER_ONLY,
    "RESOURCE_NOT_FOUND": PLACE,
    **dict.fromkeys(("ROLE_FORBIDDEN", "FUNCTION_FORBIDDEN", "SCOPE_FORBIDDEN"), NO_RIGHT),
    **dict.fromkeys(("CONFIG_BUS_LIST_INVALID", "UNKNOWN_BUS", "BUS_COUNT_UNSUPPORTED"), PORTS),
    **dict.fromkeys(
        (
            "TEMPLATE_PLATFORM_CONFLICT",
            "TEMPLATE_VERSION_MUTATED",
            "TEMPLATE_NOT_PUBLISHED",
            "CONFIG_METRIC_UNAVAILABLE",
            "CONFIG_METRIC_UNIT_MISMATCH",
        ),
        MODEL,
    ),
}

TARGET_BUSY = "那台盒子正忙，请过一会儿再试。"
# 登记换盒之前试存不过：还没有换，文字不能说“再发”
CANNOT_MOVE = {
    "SAMPLING_INTERVAL_BELOW_PROFILE": "那台盒子的探头读得太勤，请先把间隔调长再换。",
    "BUS_CAPACITY_EXCEEDED": "那台盒子的探头读得太勤，请先把间隔调长再换。",
    "MESSAGE_CAPACITY_EXCEEDED": "那台盒子上传的读数太多，请先把间隔调长再换。",
    "DEVICE_PROFILE_NOT_VERIFIED": "那台盒子还没上过线，上线后再换。",
    "BASE_BOX_WEATHER_ONLY": BASE_BOX_WEATHER_ONLY,
    "RESOURCE_NOT_FOUND": "那台盒子刚被拆回或改过，请刷新再看。",
    **{code: text for code, text in REASONS.items() if text in {TOO_MANY, MODEL, NO_RIGHT, PORTS}},
}


def address_taken(address):
    """换过来的探头还没存进设置，地址就被别的探头占了：再发多少次都不行，要先处理其中一只。"""
    return f"地址 {address} 已经有别的探头，先改那只的地址，或者取下这只。"


def _reason(error):
    if error.reason_code == "MODBUS_ADDRESS_CONFLICT" and getattr(error, "address", None):
        return address_taken(error.address)
    return REASONS.get(error.reason_code, FAILED)


@dataclass(frozen=True)
class BaseSettings:
    """盒子每一路的通信参数，按第 1 路、第 2 路的次序，键同 Bus（不含 bus_id）。
    只在盒子还没有设置、或设置里一只探头都不剩时用。"""

    buses: tuple[dict, ...] = ()


class BoxChanges:
    def __init__(self, service, configurations):
        self.service = service
        self.configurations = configurations  # BoxChangeRepository

    def sync(self, actor, org, gateway_id, change_ids: list[UUID], base: BaseSettings | None = None):
        """去掉已经不在这台盒子上的，加上 change_ids 指定换过来的，存成一版。
        返回 {saved, revision, pending_reason}；没有要存的也算 saved，有待核对的探头时除外。
        没登记权限、看不到盒子才抛 FarmError。"""
        return self._sync(actor, org, gateway_id, [str(value) for value in change_ids], base)

    def resend(self, actor, org, gateway_id):
        """“再发一次”：差额里的全部；没有差额而盒子没有接受最新设置时，原样另存一版再发。"""
        return self._sync(actor, org, gateway_id, None, None)

    def check(self, actor, org, gateway_id, devices: list[dict], *, unit_id=None, base=None):
        """登记换盒之前试存：这台盒子再加上这些探头存不存得上。什么都不留下，不行就抛 FarmError。
        给了 unit_id：当作盒子装在那口塘、每一路按 base、只接这些探头来试（换一台新盒子，盒子可以还没装）。"""
        if not actor.get("admin_user_id"):
            fail("SCOPE_FORBIDDEN", "请登录电脑后台再换探头。", 403)
        try:
            metric = (
                self.configurations.rehearse(org, gateway_id, unit_id, base.buses, devices)
                if unit_id
                else self.configurations.preview(org, gateway_id, devices)
            )
        except (MetadataRepositoryError, ConfigurationError) as error:
            code = error.reason_code
            if code in RETRY:
                fail("COLLECTION_TARGET_BUSY", TARGET_BUSY, 409)
            if code == "MODBUS_ADDRESS_CONFLICT":
                # 有一只早先换过去、还没存进设置
                fail(
                    code,
                    f"那台盒子上地址 {error.address} 有两只探头，先改一只的地址或者取下一只，再换。",
                    409,
                )
            if code not in CANNOT_MOVE:
                logger.warning("换盒试存没通过 %s：%s", gateway_id, code, exc_info=True)
            text = CANNOT_MOVE.get(code, "现在换不了，请稍后再试；一直不行请联系平台。")
            fail(code, text, 403 if text == NO_RIGHT else 409)
        except ValidationError:
            fail("CONFIG_BUS_LIST_INVALID", PORTS, 409)
        if metric:
            whose = f"地址 {metric['address']} 的探头"
            if not metric["moving"]:
                whose = "那台盒子上" + whose
            elif len(devices) == 1:
                whose = "这只探头"
            wrong = (
                "已经停用" if metric["reason_code"] == "CONFIG_METRIC_UNAVAILABLE" else "的单位和平台的对不上"
            )
            name = metric["metric_name"] or metric["metric_code"]
            fail(metric["reason_code"], f"{whose}测的“{name}”{wrong}，换过去存不上，请联系平台处理。", 409)

    def _sync(self, actor, org, gateway_id, change_ids, base):
        again = change_ids is None

        def read(tx):
            tx.iam_organizations = actor.get("iam_organizations")
            repo.authorize(tx, "transfer", write=True)
            repo.gateway_scope(tx, gateway_id, write=True)
            gap = tx.one("SELECT farm.collection_box_configuration_gap(%s) AS value", (gateway_id,))["value"]
            added = {change for item in gap["add"] for change in item["change_ids"]}
            if again:
                return gap, sorted(added), None
            missing = [change for change in change_ids if change not in added]
            return gap, [c for c in change_ids if c in added], _unsettled(tx, gateway_id, gap, missing)

        for last in (False, False, True):
            # 每次都重新读：上次没存上，可能是换盒刚被撤销，也可能别人已经存好了
            gap, wanted, reason = self.service.run(actor, org, lambda tx: tx.with_base_units(read))
            revision = gap["expected_revision"]
            if reason:
                return _pending(revision, reason)
            rejected = again and gap["sync_status"] == "FAILED"
            if not (gap["remove"] or wanted or rejected) and base is None:
                # 有待核对的探头时说不准该不该动它，不能说已经存好
                unproven = gap["unproven"] and not change_ids
                return _pending(revision, UNPROVEN) if unproven else _saved(revision)
            if not actor.get("admin_user_id"):
                return _pending(revision, "请登录电脑后台再发设置。")
            try:
                saved = self.configurations.save(
                    org, gateway_id, wanted, None if base is None else base.buses, again=again
                )
                return _saved(saved["revision"])
            except (MetadataRepositoryError, ConfigurationError) as error:
                if last or error.reason_code not in RETRY:
                    if error.reason_code not in REASONS:
                        logger.warning("盒子设置没存上 %s：%s", gateway_id, error.reason_code, exc_info=True)
                    return _pending(revision, _reason(error))
            except ValidationError:
                return _pending(revision, PORTS)


def _saved(revision):
    return {"saved": True, "revision": revision, "pending_reason": None}


def _pending(revision, reason):
    return {"saved": False, "revision": revision, "pending_reason": reason}


def _unsettled(tx, gateway_id, gap, change_ids):
    """指定的换盒不在差额里：探头已经在设置里就是存过了，否则说明原因。"""
    if not change_ids:
        return None
    rows = tx.all(
        "SELECT payload#>>'{installation,technical_asset_id}' AS asset_id FROM farm.collection_changes "
        "WHERE organization_id=%s AND change_id=ANY(%s::uuid[]) AND change_kind='TRANSFER' "
        "AND payload->>'target_gateway_id'=%s",
        (tx.org, change_ids, str(gateway_id)),
    )
    if len(rows) != len(set(change_ids)):
        fail("RESOURCE_NOT_FOUND", "换盒记录不存在或不是换到这台盒子的", 404)
    config = repo.evidence(tx, gateway_id, gap["expected_revision"]).get("config") or {}
    have = {device["asset_id"] for device in config.get("devices", [])}
    if all(row["asset_id"] in have for row in rows):
        return None
    placed = tx.one(
        "SELECT farm.collection_pond_assignment(%s,clock_timestamp())->>'resolution_state' AS state",
        (gateway_id,),
    )
    return CHANGED if placed["state"] == "RESOLVED" else PLACE
