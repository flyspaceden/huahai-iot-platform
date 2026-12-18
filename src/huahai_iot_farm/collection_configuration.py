"""移接计划导入现有受控配置journal；无MQTT、设备ACK或任意desired输入。"""

from copy import deepcopy
from typing import Literal
from uuid import UUID

from pydantic import Field, ValidationError, field_validator

from huahai_iot.sensor_configuration import GatewayConfiguration, canonical_spec

from . import collection_repository as repo
from . import collection_timeline as timeline
from . import pond_map_service as identity
from .collection_models import BASE_BOX_WEATHER_ONLY, MAX_VERSION
from .models import Command
from .repository import digest, fail


class ConfigurationImport(Command):
    reason: str = Field(min_length=1, max_length=2000)
    side: Literal["SOURCE", "TARGET"]
    expected_change_id: UUID
    expected_config_revision: int = Field(strict=True, ge=1, le=MAX_VERSION)
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("reason")
    @classmethod
    def printable_reason(cls, value):
        if any((ord(char) < 32 and char not in "\n\t") or ord(char) == 127 for char in value):
            raise ValueError("原因不能包含控制字符")
        return value


BUS_LIST_MESSAGE = "这台盒子的 485 路数和配置对不上，请刷新后重试。"
TEMPLATE_CONFLICT_MESSAGE = "这只探头的型号和本公司已有的同编号型号内容不一致，请联系平台处理。"


def _call(function, *args, **kwargs):
    from huahai_iot.sensor_configuration import ConfigurationError
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    try:
        return function(*args, **kwargs)
    except MetadataRepositoryError as error:
        if error.reason_code == "CONFIG_BUS_LIST_INVALID":  # 数据库触发器拒绝，已是 422
            fail(error.reason_code, BUS_LIST_MESSAGE, error.status_code)
        if error.reason_code == "BASE_BOX_WEATHER_ONLY":
            fail(error.reason_code, BASE_BOX_WEATHER_ONLY, error.status_code)
        if error.reason_code == "TEMPLATE_PLATFORM_CONFLICT":
            fail(error.reason_code, TEMPLATE_CONFLICT_MESSAGE, error.status_code)
        fail(error.reason_code, "采集配置请求未完成，请核对设备权限或重新读取配置", error.status_code)
    except ConfigurationError as error:
        if error.reason_code == "CONFIG_BUS_LIST_INVALID":
            fail(error.reason_code, BUS_LIST_MESSAGE, 422)
        fail(error.reason_code, "采集配置已变化或不符合设备能力，请重新读取核对", 409)


def _authorized_change(tx, identifier, adapter, *, latest):
    if adapter is None:
        fail("COLLECTION_CONFIGURATION_UNAVAILABLE", "本地配置导入服务尚未接入", 503)
    identity.write_member(tx)
    tx.require("collection.read")
    if not tx.one("SELECT nullif(current_setting('farm.admin_id',true),'') AS id")["id"]:
        fail("SCOPE_FORBIDDEN", "配置导入须使用当前后台设备配置身份", 403)
    row = repo.change(tx, identifier, latest=latest)
    if row["change_kind"] != "TRANSFER" or row["operation"] == "VOID":
        fail("COLLECTION_PLAN_INACTIVE", "这项变更不是有效的探头换盒计划", 409)
    repo.require_resources(tx, repo.change_resources(row), write=True)
    if not latest and not _plan_current(tx, row):
        # 已失效计划的回执仍需原记录范围，不能借当前配置权读取原塘历史。
        repo.change_scope(tx, row)
        for unit_id in row["payload"].get("scope_unit_ids", []):
            unit = tx.resource("unit", unit_id)
            identity.station(tx, unit["station_id"], write=True)
        for station_id in row["payload"].get("scope_station_ids", []):
            tx.resource("station", station_id)
            identity.station(tx, station_id, write=True)
    _call(adapter.authorize, [row["payload"]["source_gateway_id"], row["payload"]["target_gateway_id"]])
    return row


def _plan_current(tx, row):
    head = tx.one(
        "SELECT change_id,operation FROM farm.collection_changes WHERE organization_id=%s "
        "AND record_id=%s ORDER BY revision DESC LIMIT 1",
        (tx.org, row["record_id"]),
    )
    installation = repo.current(tx, "SENSOR", row["payload"]["physical_asset_id"])
    return bool(
        head
        and str(head["change_id"]) == str(row["change_id"])
        and head["operation"] != "VOID"
        and installation
        and installation.get("resolution_state", "RESOLVED") == "RESOLVED"
        and str(installation["basis_change_id"]) == str(row["change_id"])
    )


def _active(tx, identifier, adapter):
    row = _authorized_change(tx, identifier, adapter, latest=True)
    if not _plan_current(tx, row):
        fail("COLLECTION_PLAN_INACTIVE", "当前探头接入已变化，不能导入历史计划", 409)
    return row


def desired_for_side(baseline, payload, side, *, original_source=None, original_config=None):
    """纯构造：保持其它设备和总线，源删一支，目标添全部新输出。"""
    result = deepcopy(baseline)
    result.pop("schema", None)
    result.pop("revision", None)
    planned = deepcopy(payload["configuration_plan"]["target_device"])
    source_ref = payload["source_installation"]["technical_asset_id"]
    devices = result["devices"]
    if side == "SOURCE":
        existing = next((d for d in devices if d["asset_id"] == source_ref), None)
        if existing and original_source:
            old_channels = {c["channel_id"]: c for c in original_source["channels"]}
            current_channels = {c["channel_id"]: c for c in existing["channels"]}
            if old_channels.keys() != current_channels.keys() or any(
                current_channels[key]["binding_revision"] != channel["binding_revision"]
                or timeline.channel_semantic(baseline, existing, current_channels[key])
                != timeline.channel_semantic(original_config or baseline, original_source, channel)
                for key, channel in old_channels.items()
            ):
                fail("COLLECTION_PLAN_SOURCE_CHANGED", "源探头配置语义已变化，请先核对移接登记", 409)
        result["devices"] = [d for d in devices if d["asset_id"] != source_ref]
    else:
        existing = next((d for d in devices if d["asset_id"] == planned["asset_id"]), None)
        if existing:
            if existing != planned:
                fail("COLLECTION_PLAN_TARGET_CHANGED", "目标已存在不同的探头配置，请重新核对", 409)
        else:
            if any(
                d["bus_id"] == planned["bus_id"] and d["modbus_address"] == planned["modbus_address"]
                for d in devices
            ):
                fail("COLLECTION_ADDRESS_CONFLICT", "目标配置的总线地址已占用", 409)
            result["devices"].append(planned)
    try:
        return GatewayConfiguration.model_validate(result)
    except ValidationError:
        fail("COLLECTION_PLAN_CONFIG_INVALID", "计划与现有归档配置不兼容，请由设备管理员核对", 409)


def _side(tx, row, side, snapshot, *, revision=None):
    payload = row["payload"]
    gateway = payload["source_gateway_id" if side == "SOURCE" else "target_gateway_id"]
    expected = revision if revision is not None else snapshot["desired_revision"]
    proof = repo.evidence(tx, gateway, expected)
    if not proof.get("config") or snapshot.get("binding_current") is not True:
        fail("COLLECTION_PLAN_CONFIG_INVALID", "设备技术站点或归档配置不可用", 409)
    original = repo.evidence(
        tx, payload["source_gateway_id"], payload["configuration_plan"]["source_config_revision"]
    )
    original_device = next(
        (
            d
            for d in original["config"]["devices"]
            if d["asset_id"] == payload["source_installation"]["technical_asset_id"]
        ),
        None,
    )
    desired = desired_for_side(
        proof["config"], payload, side, original_source=original_device, original_config=original["config"]
    )
    if side == "TARGET":
        planned = payload["configuration_plan"]["target_device"]
        for channel in planned["channels"]:
            instance = tx.one(
                "SELECT semantic FROM farm.sensor_channel_instances WHERE organization_id=%s "
                "AND gateway_id=%s AND channel_id=%s AND binding_revision=%s",
                (tx.org, gateway, channel["channel_id"], channel["binding_revision"]),
            )
            if not instance or instance["semantic"] != timeline.channel_semantic(
                proof["config"], planned, channel
            ):
                fail("COLLECTION_PLAN_TARGET_CHANGED", "目标总线或绑定语义已变化，请先更正移接登记", 409)
    already_configured = canonical_spec(desired) == canonical_spec(
        GatewayConfiguration.model_validate(
            {key: value for key, value in proof["config"].items() if key not in {"schema", "revision"}},
            context={"catalog_archive": True},
        )
    )
    requires_point = side == "TARGET" and not already_configured
    plan_hash = digest(
        {
            "change_id": row["change_id"],
            "side": side,
            "gateway_id": gateway,
            "expected_config_revision": expected,
            "desired": canonical_spec(desired),
        }
    )
    return {
        "gateway_id": gateway,
        "expected_config_revision": expected,
        "desired": desired.model_dump(mode="json"),
        "plan_hash": plan_hash,
        "sync_status": snapshot.get("sync_status", "NOT_CONFIGURED"),
        "requires_point_creation": requires_point,
        "requires_target_authorization": side == "TARGET",
        "already_configured": already_configured,
    }, desired


def plan(tx, identifier, adapter):
    row = _active(tx, identifier, adapter)
    result = {
        "change_id": row["change_id"],
        "physical_asset_id": row["payload"]["physical_asset_id"],
        "device_applied": False,
    }
    for side in ["SOURCE", "TARGET"]:
        gateway = row["payload"]["source_gateway_id" if side == "SOURCE" else "target_gateway_id"]
        result[side.lower()] = _side(tx, row, side, _call(adapter.get, gateway))[0]
    return result


def authorize_import_receipt(tx, response, route_key, adapter):
    if not str(route_key).startswith("collection:configuration_import:"):
        fail("SCOPE_FORBIDDEN", "未知配置导入回执", 403)
    row = _authorized_change(tx, response["change_id"], adapter, latest=False)
    side = response.get("side")
    if side not in {"SOURCE", "TARGET"} or str(response.get("gateway_id")) != str(
        row["payload"]["source_gateway_id" if side == "SOURCE" else "target_gateway_id"]
    ):
        fail("SCOPE_FORBIDDEN", "配置导入回执目标不一致", 403)
    if side == "TARGET":
        _call(adapter.authorize_target, response["gateway_id"])
    response.update(historical=True, current_plan_active=_plan_current(tx, row))


def import_plan(tx, identifier, body: ConfigurationImport, adapter, trace_id=None):
    row = _active(tx, identifier, adapter)
    if str(body.expected_change_id) != str(row["change_id"]):
        fail("VERSION_CONFLICT", "移接登记已有新版本，请重新读取", 409)
    gateway = row["payload"]["source_gateway_id" if body.side == "SOURCE" else "target_gateway_id"]
    if body.side == "TARGET":
        _call(adapter.authorize_target, gateway)
    snapshot = _call(adapter.get, gateway)
    view, desired = _side(tx, row, body.side, snapshot, revision=body.expected_config_revision)
    if view["plan_hash"] != body.plan_hash:
        fail("COMMAND_PAYLOAD_CONFLICT", "配置计划快照不同，请保留原命令重新核对", 409)
    route = f"collection:configuration_import:{identifier}:{body.side}"

    def apply():
        if view["requires_point_creation"]:
            _call(
                adapter.ensure_point,
                identifier,
                gateway,
                row["payload"]["configuration_plan"]["target_device"]["point_id"],
                body.client_command_id,
                body.reason,
            )
        if _call(adapter.validate_templates, gateway, desired) is not True:
            fail("PUBLISHED_TEMPLATE_UNTRUSTED", "计划未通过原已发布模板或采集点校验", 422)
        saved = _call(
            adapter.save,
            gateway,
            desired,
            body.expected_config_revision,
            "collection:" + str(body.client_command_id) + ":" + body.side,
            trace_id=trace_id,
            change_id=identifier,
            side=body.side,
            command_payload_hash=digest(body.model_dump(mode="json")),
        )
        return {
            **saved,
            "change_id": row["change_id"],
            "record_id": row["record_id"],
            "records": [],
            "side": body.side,
            "gateway_id": gateway,
            "device_applied": False,
            "application_status": "PENDING_NOT_APPLIED",
        }

    # 不持有collection写锁跨连接调用adapter；真正save由同DB事务的plan-bound RPC复核。
    response = tx.command(route, body, apply)
    authorize_import_receipt(tx, response, route, adapter)
    return response
