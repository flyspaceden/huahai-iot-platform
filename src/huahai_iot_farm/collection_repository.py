"""采集归属仓储；所有调用沿当次公司/IAM上下文，不保存授权快照。"""

from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from . import collection_timeline as timeline
from . import pond_map_service as identity
from .repository import FarmError, fail


def authorize(tx, action, *, write=False):
    (identity.write_member if write else identity.member)(tx)
    tx.require("collection." + action)


def evidence(tx, gateway_id, revision=None):
    value = tx.one("SELECT farm.collection_gateway_evidence(%s,%s) AS value", (gateway_id, revision))["value"]
    if not value:
        fail()
    return value


def asset_evidence(tx, identifier, when):
    proof = tx.one("SELECT farm.collection_asset_evidence(%s,%s) AS value", (identifier, when))["value"]
    if not proof:
        fail("COLLECTION_CONFIG_UNPROVEN", "该时刻的探头接入缺少可证明的真实归档配置", 409)
    return proof


def installation_channels(tx, installation, proof, device):
    result = []
    for channel in device["channels"]:
        value = tx.one(
            "SELECT c.* FROM farm.sensor_channel_instances c WHERE c.organization_id=%s AND "
            "c.physical_asset_id=%s AND c.gateway_id=%s AND c.technical_asset_id=%s AND c.channel_id=%s "
            "AND c.binding_revision=%s AND c.config_revision<=%s AND (c.channel_instance_id=ANY(%s::uuid[]) "
            "OR farm.collection_same_installation_basis(c.installation_basis_change_id,%s)) "
            "ORDER BY c.config_revision DESC LIMIT 1",
            (
                tx.org,
                installation["physical_asset_id"],
                installation["gateway_id"],
                device["asset_id"],
                channel["channel_id"],
                channel["binding_revision"],
                proof["config_revision"],
                installation["channel_instance_ids"],
                installation["basis_change_id"],
            ),
        )
        if not value or value["semantic"] != timeline.channel_semantic(proof["config"], device, channel):
            fail("COLLECTION_CONFIG_UNPROVEN", "归档输出与已确认实物的接入依据不一致", 409)
        result.append(value)
    return result


def state(tx, kind, identifier, *, lock=False):
    return tx.one(
        "SELECT * FROM farm.collection_resources WHERE organization_id=%s AND kind=%s AND id=%s"
        + (" FOR UPDATE" if lock else ""),
        (tx.org, kind, identifier),
    ) or {
        "organization_id": tx.org,
        "kind": kind,
        "id": identifier,
        "version": 0,
        "timeline_version": 0,
        "control_generation": 0,
        "control_paused": True,
    }


def periods(tx, kind, identifier):
    table, key = (
        ("gateway_deployment_periods", "gateway_id")
        if kind == "GATEWAY"
        else ("sensor_installation_periods", "physical_asset_id")
    )
    return tx.all(
        f"SELECT * FROM farm.{table} WHERE organization_id=%s AND {key}=%s "
        "AND version=(SELECT timeline_version FROM farm.collection_resources "
        "WHERE organization_id=%s AND kind=%s AND id=%s) "
        "ORDER BY valid_from",
        (tx.org, identifier, tx.org, kind, identifier),
    )


def current(tx, kind, identifier, when=None):
    when = when or datetime.now(UTC)
    recorded = timeline.at(periods(tx, kind, identifier), when)
    if recorded:
        return recorded
    initial = initial_binding(tx, kind, identifier, when)
    return timeline.at([initial], when) if initial else None


def initial_binding(tx, kind, identifier, when=None):
    available = tx.one("SELECT to_regprocedure('farm.collection_initial_binding(text,uuid,timestamptz)') IS NOT NULL AS available")
    if not available or not available.get("available"):
        return None
    value = tx.one("SELECT farm.collection_initial_binding(%s,%s,%s) AS value", (kind, identifier, when or datetime.now(UTC)))
    return value["value"] if value else None


def sensor(tx, identifier):
    row = tx.one(
        "SELECT * FROM farm.physical_sensor_assets WHERE organization_id=%s AND physical_asset_id=%s",
        (tx.org, identifier),
    )
    if not row:
        fail()
    return row


def gateway_scope(tx, identifier, *, write=False, when=None):
    proof = evidence(tx, identifier)
    deployment = current(tx, "GATEWAY", identifier, when)
    if deployment:
        tx.resource("unit", deployment["unit_id"])
        station_id = deployment["station_id"]
    else:
        tx.resource("station", proof["station_id"])
        station_id = proof["station_id"]
    if write:
        identity.station(tx, station_id, write=True)
    return proof


def sensor_gateway(tx, item, installation, when=None):
    """探头算在哪台盒子上：装着看现在这台，没装看最后装过的那台，从没装过看当初登记的那台。"""
    if installation:
        return installation["gateway_id"]
    point = timeline.instant(when or datetime.now(UTC))
    past = [
        row
        for row in periods(tx, "SENSOR", item["physical_asset_id"])
        if timeline.instant(row["valid_from"]) <= point
    ]
    return past[-1]["gateway_id"] if past else item["origin_gateway_id"]


def probe_plan_span(tx, identifier):
    """探头的登记计划（盒子、设备号、最早时间、全部通道实例），没有计划为 None。"""
    return tx.one("SELECT farm.collection_probe_plan_span(%s) AS value", (identifier,))["value"]


def sensor_scope(tx, identifier, *, write=False, when=None):
    item = sensor(tx, identifier)
    installation = current(tx, "SENSOR", identifier, when)
    gateway_scope(tx, sensor_gateway(tx, item, installation, when), write=write, when=when)
    if installation and installation.get("resolution_state") == "UNPROVEN":
        for change_id in installation["related_change_ids"]:
            related = change(tx, change_id, latest=False)
            for kind, gateway in change_resources(related):
                if kind == "GATEWAY":
                    gateway_scope(tx, gateway, write=write, when=related["occurred_at"])
    return item


def pending_scope(tx, sensor_id, related_change_ids=None):
    """待核对值只沿实物及原记录完整范围读取，不向猜测塘授予生产权限。"""
    sensor_scope(tx, sensor_id)
    current_installation = current(tx, "SENSOR", sensor_id)
    identifiers = (
        related_change_ids
        if related_change_ids is not None
        else (current_installation.get("related_change_ids", []) if current_installation else [])
    )
    for change_id in identifiers:
        row = change(tx, change_id, latest=False)
        if str(row["payload"].get("physical_asset_id")) != str(sensor_id):
            fail()
        change_scope(tx, row, full=True)


def require_resources(tx, resources, *, write=False):
    for kind, identifier in sorted(resources):
        (gateway_scope if kind == "GATEWAY" else sensor_scope)(tx, identifier, write=write)


def expected(tx, resources):
    return [
        {"kind": kind, "id": str(identifier), "version": state(tx, kind, identifier)["version"]}
        for kind, identifier in sorted(resources)
    ]


def lock_and_compare(tx, supplied, required, *, generated=()):
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-collection:{tx.org}",))
    wanted = {(kind, str(identifier)) for kind, identifier in required} - set(generated)
    seen = {(value.kind, str(value.id)): value.version for value in supplied}
    if set(seen) != wanted:
        fail("COLLECTION_EXPECTED_RESOURCES_REQUIRED", "请重新读取全部源、目标设备版本", 409)
    result = {}
    for kind, identifier in sorted(required):
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-collection:{kind}:{identifier}",)
        )
        row = state(tx, kind, identifier, lock=True)
        if (kind, str(identifier)) in wanted and row["version"] != seen[(kind, str(identifier))]:
            fail("VERSION_CONFLICT", "设备归属已有新版本，请重新读取后核对", 409)
        result[(kind, str(identifier))] = row
    return result


def events(tx, resources):
    # 按被影响资源的当前逻辑头取证；不扫描全公司历史，也不设永久写入次数上限。
    clauses, params = [], [tx.org]
    for kind, identifier in sorted(resources):
        clauses.append("c.resources @> %s::jsonb")
        params.append(Jsonb([{"kind": kind, "id": str(identifier)}]))
    if not clauses:
        fail("VALIDATION_FAILED", "缺少被影响的设备资源", 422)
    return tx.all(
        "SELECT c.* FROM farm.collection_changes c WHERE c.organization_id=%s AND ("
        + " OR ".join(clauses)
        + ") AND NOT EXISTS(SELECT 1 FROM farm.collection_changes n "
        "WHERE n.supersedes_change_id=c.change_id) ORDER BY c.attribution_revision",
        params,
    )


def change(tx, identifier, *, latest=True):
    row = tx.one(
        "SELECT * FROM farm.collection_changes WHERE organization_id=%s AND change_id=%s",
        (tx.org, identifier),
    )
    if not row:
        fail()
    if latest:
        head = tx.one(
            "SELECT * FROM farm.collection_changes WHERE organization_id=%s AND record_id=%s "
            "ORDER BY revision DESC LIMIT 1",
            (tx.org, row["record_id"]),
        )
        if head["change_id"] != row["change_id"]:
            fail("VERSION_CONFLICT", "该登记已有更正版本，请重新读取", 409)
    return row


def change_resources(row):
    return {(value["kind"], str(value["id"])) for value in row["resources"]}


def change_scope(tx, row, *, edit=False, full=False):
    require_resources(tx, change_resources(row), write=edit)
    # 原、目标塘也核验；设备后来移走不消除原事实的范围保护。
    for key in ("unit_id", "target_unit_id"):
        if row["payload"].get(key):
            target = tx.resource("unit", row["payload"][key])
            if edit:
                identity.station(tx, target["station_id"], write=True)
    for unit_id in row["payload"].get("scope_unit_ids", []):
        target = tx.resource("unit", unit_id)
        if edit:
            identity.station(tx, target["station_id"], write=True)
    for station_id in row["payload"].get("scope_station_ids", []):
        tx.resource("station", station_id)
        if edit:
            identity.station(tx, station_id, write=True)
    if full:
        for snapshot in row["before_value"].get("deployments", []) + row["after_value"].get(
            "deployments", []
        ):
            tx.resource("unit", snapshot["unit_id"])
    # 改别人的设备登记：看本次动作的码（edit 为 "correct" / "void"；不知道具体动作时任一即可）
    codes = {"collection." + edit} if edit in {"correct", "void"} else {"collection.correct", "collection.void"}
    if (
        edit
        and str(row["original_author_id"]) != str(tx.actor)
        and not tx.permissions() & codes
    ):
        fail("SCOPE_FORBIDDEN", "没有更正或撤销他人设备登记的权限", 403)


def can_scope(callback):
    try:
        callback()
        return True
    except FarmError as error:
        if error.status in {403, 404}:
            return False
        raise


def attribution_revision(tx):
    return tx.one("SELECT farm.collection_revision_for(%s) AS revision", (tx.org,))["revision"]


def control_context(tx, identifier):
    return tx.one("SELECT farm.collection_control_context(%s) AS value", (identifier,))["value"]


def resolve_collection(
    tx,
    gateway_id,
    config_revision,
    config_hash,
    technical_asset_id,
    channel_id,
    binding_revision,
    observed_at,
    *,
    config_epoch=None,
    technical_station_id=None,
    node_id=None,
    metric_code=None,
    point_id=None,
    at_change_id=None,
):
    if at_change_id is not None:
        fail("VALIDATION_FAILED", "历史依据查询不接受未实现的指定版本回放", 422)
    result = tx.one(
        "SELECT farm.resolve_collection_source(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS value",
        (
            gateway_id,
            config_epoch,
            config_revision,
            config_hash,
            technical_asset_id,
            channel_id,
            binding_revision,
            observed_at,
            metric_code,
        ),
    )["value"]
    if (
        technical_station_id is not None
        and str(result.get("technical_station_id")) != str(technical_station_id)
    ) or (node_id is not None and result.get("node_id") != node_id):
        return {
            **result,
            "resolution_state": "UNPROVEN",
            "reason_code": "COLLECTION_TECHNICAL_IDENTITY_MISMATCH",
            "business_station_id": None,
            "unit_id": None,
            "is_current": False,
        }
    if point_id is not None:
        proof = evidence(tx, gateway_id, config_revision)
        device = next(
            (
                d
                for d in (proof.get("config") or {}).get("devices", [])
                if d["asset_id"] == technical_asset_id
            ),
            None,
        )
        if not device or device["point_id"] != str(point_id):
            return {
                **result,
                "resolution_state": "UNPROVEN",
                "reason_code": "COLLECTION_CHANNEL_UNPROVEN",
                "business_station_id": None,
                "unit_id": None,
                "is_current": False,
            }
    return result
