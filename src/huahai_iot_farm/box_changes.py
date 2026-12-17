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
from .repository import fail

logger = logging.getLogger(__name__)

BUSY = "盒子正忙，请稍后再发一次。"
NO_RIGHT = "没有权限存盒子设置，请联系公司负责人。"
TOO_OFTEN = "这台盒子的探头读得太勤，请把间隔调长后再发。"
TOO_MANY = "这台盒子接的探头太多，装不下了。"
MODEL = "这只探头的型号对不上，请联系平台处理。"
PLACE = "盒子现在不在塘或地块上，装好后再发。"
PORTS = "盒子的接口和设置对不上，请联系平台处理。"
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
    "COLLECTION_POINT_CONFLICT": "这只探头还记在别的塘，请联系平台处理。",
    "COLLECTION_TARGET_INACTIVE": "这口塘或地块已经停用，请先恢复。",
    "GATEWAY_REVOKED_IMMUTABLE": "盒子已经报废，不能再发设置。",
    "GATEWAY_MOVE_REQUIRES_MIGRATION": "盒子的归属改过，请联系平台处理。",
    "CONFIG_GATEWAY_BINDING_CHANGED": "盒子的归属改过，请联系平台处理。",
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
        返回 {saved, revision, pending_reason}；没有要存的也算 saved。没登记权限、看不到盒子才抛 FarmError。"""
        return self._sync(actor, org, gateway_id, [str(value) for value in change_ids], base)

    def resend(self, actor, org, gateway_id):
        """“再发一次”：差额里的全部。"""
        return self._sync(actor, org, gateway_id, None, None)

    def _sync(self, actor, org, gateway_id, change_ids, base):
        def read(tx):
            tx.iam_organizations = actor.get("iam_organizations")
            repo.authorize(tx, "transfer", write=True)
            repo.gateway_scope(tx, gateway_id, write=True)
            gap = tx.one("SELECT farm.collection_box_configuration_gap(%s) AS value", (gateway_id,))["value"]
            added = {change for item in gap["add"] for change in item["change_ids"]}
            if change_ids is None:
                return gap, sorted(added), None
            missing = [change for change in change_ids if change not in added]
            return gap, change_ids, _unsettled(tx, gateway_id, gap, missing)

        gap, wanted, reason = self.service.run(actor, org, read)
        revision = gap["expected_revision"]
        if reason:
            return _pending(revision, reason)
        if (
            not gap["remove"]
            and not any(set(wanted) & set(item["change_ids"]) for item in gap["add"])
            and base is None
        ):
            return {"saved": True, "revision": revision, "pending_reason": None}
        if not actor.get("admin_user_id"):
            return _pending(revision, "请登录电脑后台再发设置。")
        for last in (False, False, True):
            try:
                saved = self.configurations.save(
                    org, gateway_id, wanted, None if base is None else base.buses
                )
                return {"saved": True, "revision": saved["revision"], "pending_reason": None}
            except (MetadataRepositoryError, ConfigurationError) as error:
                if last or error.reason_code not in RETRY:
                    if error.reason_code not in REASONS:
                        logger.warning("盒子设置没存上 %s：%s", gateway_id, error.reason_code, exc_info=True)
                    return _pending(revision, REASONS.get(error.reason_code, FAILED))
            except ValidationError:
                return _pending(revision, PORTS)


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
