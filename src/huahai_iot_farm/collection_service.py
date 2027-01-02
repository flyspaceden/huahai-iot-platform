"""采集移动业务登记；不操作网关技术目录、Broker或现场控制。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from . import collection_models as m
from . import collection_repository as repo
from . import collection_timeline as timeline
from . import pond_map_service as identity
from . import weather_points
from .repository import FarmError, fail, items, serializable

ACTIONS = {
    "register": "REGISTER",
    "deploy": "DEPLOY",
    "transfer": "TRANSFER",
    "correct": "CORRECT",
    "void": "VOID",
    "review": "REVIEW",
    "control_pause": "CONTROL_PAUSE",
    "control_reconfirm": "CONTROL_RECONFIRM",
}


def _resources(*values):
    return {(kind, str(identifier)) for kind, identifier in values}


def _json(value):
    return Jsonb(serializable(value))


def authorize_receipt(tx, response, route_key):
    action = str(route_key).split(":")[1] if str(route_key).startswith("collection:") else ""
    # 拆回 / 报废沿用换塘的权限（collection.deploy），取下探头沿用换盒的（collection.transfer），不另设权限名
    action = {
        "reconfirm": "control_reconfirm",
        "pause": "control_pause",
        "retire": "deploy",
        "remove": "transfer",
        "relocate": "transfer",
    }.get(action, action)
    if action not in ACTIONS:
        fail("SCOPE_FORBIDDEN", "未知采集命令动作", 403)
    repo.authorize(tx, action, write=True)
    row = repo.change(tx, response.get("change_id"), latest=False)
    repo.change_scope(tx, row, edit=action if action in {"correct", "void"} else False)


def _command(tx, route, body, callback):
    # 旧回执也按记录的全部原源/目标核权，不能只检查设备现在所在塘。
    old = tx.one(
        "SELECT response FROM farm.command_receipts WHERE organization_id=%s AND "
        "actor_id=%s AND client_command_id=%s",
        (tx.org, tx.actor, body.client_command_id),
    )
    if old and old["response"].get("change_id"):
        authorize_receipt(tx, old["response"], route)
    return tx.command(route, body, callback)


def _editable_fields(row):
    payload = row["payload"]
    result = {key: payload[key] for key in ("target_unit_id", "target_gateway_id") if key in payload}
    if row["change_kind"] == "TRANSFER":
        result.update(
            target_technical_asset_id=row["payload"]["installation"]["technical_asset_id"]
            if row["payload"]["configuration_plan"].get("already_configured")
            else None,
            target_bus_id=payload["installation"]["bus_id"],
            target_modbus_address=payload["installation"]["modbus_address"],
        )
    return result


def _bounded_options(rows):
    if len(rows) > 1000:
        fail("COLLECTION_OPTIONS_LIMIT", "候选目录过多，请缩小授权范围后重试", 409)


def _source_options(tx, kind, when):
    sources = []
    if kind in {"CORRECT", "VOID", "REVIEW"}:
        rows = tx.all(
            "SELECT c.* FROM farm.collection_changes c WHERE c.organization_id=%s AND NOT "
            "EXISTS(SELECT 1 FROM farm.collection_changes n WHERE "
            "n.supersedes_change_id=c.change_id) ORDER BY c.received_at DESC,c.change_id DESC"
            " LIMIT 1001",
            (tx.org,),
        )
        _bounded_options(rows)
        for row in rows:
            if repo.can_scope(lambda row=row: repo.change_scope(tx, row, edit=kind != "REVIEW")):
                view = _change_view(tx, row)
                if kind in view["allowed_actions"]:
                    sources.append(
                        {
                            **view,
                            "name": {
                                "DEPLOY": "盒子换塘",
                                "RETIRE": "盒子拆回 / 报废",
                                "REGISTER": "探头登记",
                                "TRANSFER": "探头换盒",
                                "REMOVE": "取下探头",
                            }.get(row["change_kind"], "采集变更"),
                        }
                    )
    elif kind == "TRANSFER":
        rows = tx.all(
            "SELECT physical_asset_id FROM farm.physical_sensor_assets WHERE "
            "organization_id=%s ORDER BY physical_asset_id LIMIT 1001",
            (tx.org,),
        )
        _bounded_options(rows)
        for row in rows:
            if repo.can_scope(lambda row=row: repo.sensor_scope(tx, row["physical_asset_id"], write=True)):
                view = _equipment_row(tx, "SENSOR", row["physical_asset_id"])
                sources.append({**view, "source_id": view["equipment_id"]})
    else:
        rows = tx.all("SELECT value FROM farm.collection_gateway_catalog() value LIMIT 1001")
        _bounded_options(rows)
        for row in rows:
            identifier = row["value"]["gateway_id"]
            if kind == "DEPLOY" and row["value"]["station_status"] != "ACTIVE":
                continue
            if repo.can_scope(lambda identifier=identifier: repo.gateway_scope(tx, identifier, write=True)):
                view = _equipment_row(tx, "GATEWAY", identifier)
                sources.append({**view, "source_id": view["equipment_id"]})
    if len(sources) > 1000:
        fail("COLLECTION_OPTIONS_LIMIT", "候选过多，请缩小授权范围", 409)
    return {
        "kind": kind,
        "source_id": None,
        "occurred_at": when,
        "sources": sources,
        "expected": [],
        "gateways": [],
        "units": [],
        "sensors": [],
        "source": None,
        "change": None,
    }


def _source_id(row):
    return (
        row["payload"].get("physical_asset_id")
        if row["change_kind"] in {"TRANSFER", "REMOVE"}
        else row["payload"].get("gateway_id")
    )


def _allowed(tx):
    return [name for action, name in ACTIONS.items() if "collection." + action in tx.permissions()]


RETIRE_LABELS = {"DETACHED": "已拆回", "SCRAPPED": "已报废"}


def retirement(tx, gateway_id):
    """盒子按实际时间最后一次部署类登记是拆回 / 报废时给出状态；之后又装到塘则为 None。"""
    return latest_retirement(repo.events(tx, {("GATEWAY", str(gateway_id))}), gateway_id)


def latest_retirement(events, gateway_id):
    rows = [
        row
        for row in timeline.active_revisions(events)
        if row["change_kind"] in {"DEPLOY", "RETIRE"}
        and str(row["payload"].get("gateway_id")) == str(gateway_id)
    ]
    if not rows:
        return None
    last = max(rows, key=lambda row: (timeline.instant(row["occurred_at"]), str(row["change_id"])))
    if last["change_kind"] != "RETIRE":
        return None
    disposition = last["payload"]["disposition"]
    return {
        "disposition": disposition,
        "label": RETIRE_LABELS[disposition],
        "occurred_at": last["occurred_at"],
        "change_id": str(last["change_id"]),
    }


def _technical(tx, gateway_id):
    proof = repo.evidence(tx, gateway_id)
    deployment = repo.current(tx, "GATEWAY", gateway_id)
    status = proof["sync_status"]
    if deployment and str(deployment["station_id"]) != str(proof["station_id"]):
        status = "REQUIRES_ADMISSION" if proof.get("source_type") == "DEVICE" else "PENDING_CONFIGURATION"
    elif any(
        not any(
            d["asset_id"] == p["technical_asset_id"] for d in (proof.get("config") or {}).get("devices", [])
        )
        for p in _installations(tx, [str(gateway_id)])  # 只查这台盒子的：设备名单每一行都要问一次
        if timeline.at([p], datetime.now(UTC))
    ):
        status = "PENDING_CONFIGURATION"
    return {
        "status": status,
        "desired_revision": proof["desired_revision"],
        "reported_revision": proof["reported_revision"],
    }


def _control(tx, gateway_id):
    context = repo.control_context(tx, gateway_id)
    snapshot = None
    if context.get("deployment_period_id"):
        snapshot = {
            "generation": context["control_generation"],
            "deployment_version": context["deployment_version"],
            "unit_id": context["unit_id"],
            "equipment_set_hash": context["equipment_set_hash"],
        }
    return {
        "state": "RECONFIRMED" if context.get("reconfirmed") else "PAUSED",
        "generation": context.get("control_generation", 0),
        "confirmation_snapshot": snapshot,
    }


def _period_view(tx, row):
    if not row:
        return None
    result = dict(row)
    if row.get("unit_id"):
        unit = tx.resource("unit", row["unit_id"])
        setting = tx.one(
            "SELECT business_timezone FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
            (tx.org, row["station_id"]),
        )
        result.update(
            unit_name=unit["name"],
            unit_code=unit["code"],
            business_timezone=setting["business_timezone"] if setting else None,
        )
        if unit["unit_type"] == "STATION":  # 直接装在基地上，不给塘的编号
            result.update(unit_id=None, unit_code=None, place="STATION")
    return result


def _discrepancy(period):
    unproven = period and period.get("resolution_state") == "UNPROVEN"
    return {
        "state": "NEEDS_REVIEW" if unproven else "CLEAR",
        "reason_codes": period.get("discrepancy_codes", []) if unproven else [],
        "change_ids": period.get("related_change_ids", []) if unproven else [],
    }


def _box_state(tx, gateway, seen):
    """盒子的配置和控制状态。名单里同一台盒子上的几支探头共用一次结果（seen：这次请求里算过的）。"""
    if seen is None:
        return _technical(tx, gateway), _control(tx, gateway)
    if gateway not in seen:
        seen[gateway] = (_technical(tx, gateway), _control(tx, gateway))
    return seen[gateway]


def _equipment_row(tx, kind, identifier, *, history=False, seen=None):
    if kind == "GATEWAY":
        proof = repo.gateway_scope(tx, identifier)
        asset = None
        gateway = str(identifier)
        name = proof["name"]
        installation = None
        deployment = repo.current(tx, kind, identifier)
    else:
        asset = repo.sensor_scope(tx, identifier)
        installation = repo.current(tx, kind, identifier)
        gateway = str(repo.sensor_gateway(tx, asset, installation))
        proof = repo.evidence(tx, gateway)
        name = asset["name"]
        deployment = repo.current(tx, "GATEWAY", gateway)
        if installation and installation.get("resolution_state") == "UNPROVEN":
            deployment = None
    setting = tx.one(
        "SELECT business_timezone FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
        (tx.org, deployment["station_id"] if deployment else proof["station_id"]),
    )
    if installation and installation.get("resolution_state") == "UNPROVEN":
        setting = None
    state = repo.state(tx, kind, identifier)
    expected_resources = _resources((kind, identifier), ("GATEWAY", gateway))
    technical, control = _box_state(tx, gateway, seen)
    result = {
        "kind": kind,
        "equipment_id": str(identifier),
        "name": name,
        "version": state["version"],
        "managed": bool(asset)
        or bool(
            tx.one(
                "SELECT 1 FROM farm.gateway_deployment_periods WHERE organization_id=%s AND gateway_id=%s "
                "UNION ALL SELECT 1 FROM farm.physical_sensor_assets WHERE organization_id=%s "
                "AND origin_gateway_id=%s LIMIT 1",
                (tx.org, gateway, tx.org, gateway),
            )
        ),
        "business_timezone": setting["business_timezone"] if setting else None,
        "gateway_id": gateway,
        "physical_asset_id": str(identifier) if asset else None,
        "current_deployment": _period_view(tx, deployment),
        "current_installation": installation,
        "discrepancy": _discrepancy(installation),
        "technical_sync": technical,
        "control": control,
        "expected": repo.expected(tx, expected_resources),
        "allowed_actions": [
            action
            for action in _allowed(tx)
            if action
            in (
                {"REGISTER", "DEPLOY", "CONTROL_PAUSE", "CONTROL_RECONFIRM"}
                if kind == "GATEWAY"
                else {"TRANSFER"}
            )
        ],
        "retirement": retirement(tx, gateway) if kind == "GATEWAY" and not deployment else None,
        # 盒子所属基地（技术登记）：不在塘里时“装到塘”只列这个基地的塘
        "home_station_id": str(proof["station_id"]),
    }
    if kind == "GATEWAY":
        if (result["retirement"] or {}).get("disposition") == "SCRAPPED":
            # 已报废：不能再换塘 / 装到塘，也不能再拆回 / 报废
            result["allowed_actions"] = [a for a in result["allowed_actions"] if a != "DEPLOY"]
        elif "collection.deploy" in tx.permissions():
            result["allowed_actions"].append("RETIRE")
    if history:
        result["deployments"] = [_period_view(tx, p) for p in repo.periods(tx, "GATEWAY", gateway)]
        result["installations"] = repo.periods(tx, "SENSOR", identifier) if asset else []
        for prior in result["installations"]:
            repo.gateway_scope(tx, prior["gateway_id"], when=prior["valid_from"])
        result["channels"] = tx.all(
            "SELECT "
            "channel_instance_id,gateway_id,channel_id,metric_code,channel_key,unit,config_revision,"
            "binding_revision,predecessor_id,creation_basis,created_by,technical_created_by,"
            "installation_basis_change_id,created_at"
            " FROM farm.sensor_channel_instances WHERE organization_id=%s AND "
            + ("physical_asset_id=%s" if asset else "gateway_id=%s")
            + " ORDER BY created_at,channel_instance_id LIMIT 1000",
            (tx.org, identifier),
        )
    return result


def equipment(tx, kind="GATEWAY"):
    identity.member(tx)
    if kind not in {"GATEWAY", "SENSOR"}:
        fail("VALIDATION_FAILED", "未知设备类型", 422)
    tx.require("collection.read")
    if kind == "GATEWAY":
        rows = tx.page(
            "SELECT (e.value->>'gateway_id')::uuid AS equipment_id FROM "
            "farm.collection_gateway_catalog() e(value) ORDER BY e.value->>'gateway_id'",
            (),
            id_key="equipment_id",
        )
    else:
        rows = tx.page(
            "SELECT physical_asset_id AS equipment_id FROM farm.physical_sensor_assets WHERE "
            "organization_id=%s ORDER BY physical_asset_id",
            (tx.org,),
            id_key="equipment_id",
        )
    result, seen = [], {}
    for row in rows:
        if repo.can_scope(
            lambda row=row: (
                repo.gateway_scope(tx, row["equipment_id"])
                if kind == "GATEWAY"
                else repo.sensor_scope(tx, row["equipment_id"])
            )
        ):
            result.append(_equipment_row(tx, kind, row["equipment_id"], seen=seen))
    return {**items(rows), "items": result}


def gateway_detail(tx, identifier):
    repo.authorize(tx, "read")
    return _equipment_row(tx, "GATEWAY", identifier, history=True)


def sensor_detail(tx, identifier):
    repo.authorize(tx, "read")
    return _equipment_row(tx, "SENSOR", identifier, history=True)


def _registration_candidates(tx, proof):
    result = []
    for device in (proof.get("config") or {}).get("devices", []):
        asset = tx.one(
            "SELECT * FROM farm.physical_sensor_assets WHERE organization_id=%s "
            "AND origin_gateway_id=%s AND origin_technical_asset_id=%s",
            (tx.org, proof["gateway_id"], device["asset_id"]),
        )
        state = (
            "NEW"
            if not asset
            else "ASSIGNED"
            if repo.current(tx, "SENSOR", asset["physical_asset_id"])
            else "RESTORABLE"
        )
        resources = _resources(("GATEWAY", proof["gateway_id"]))
        if asset:
            resources.add(("SENSOR", str(asset["physical_asset_id"])))
        result.append(
            {
                "technical_asset_id": device["asset_id"],
                "name": device.get("template", {}).get("model_name", device["asset_id"]),
                "bus_id": device["bus_id"],
                "modbus_address": device["modbus_address"],
                "point_id": device["point_id"],
                "channel_count": len(device["channels"]),
                "physical_asset_id": str(asset["physical_asset_id"]) if asset else None,
                "registration_state": state,
                "expected": repo.expected(tx, resources),
            }
        )
    return result


def _box_stations(tx, gateway_id):
    """盒子算在哪个基地：在塘里只看那口塘；不在塘里，最后一口塘的基地和登记的基地都算（以前有跨过基地的盒子）。"""
    position = repo.current(tx, "GATEWAY", gateway_id)
    if position:
        return {str(position["station_id"])}
    stations = {str(repo.evidence(tx, gateway_id)["station_id"])}
    periods = repo.periods(tx, "GATEWAY", gateway_id)
    if periods:
        stations.add(str(periods[-1]["station_id"]))
    return stations


def _require_same_base(tx, gateway_id, target_station_id):
    if str(target_station_id) not in _box_stations(tx, gateway_id):
        fail("COLLECTION_OTHER_BASE", "盒子只能在同一个基地里换地方", 409)


def _registered_base_active(tx, gateway_id):
    return repo.evidence(tx, gateway_id)["station_status"] == "ACTIVE"


def _require_registered_base_active(tx, gateway_id):
    """设备认证和收数只认登记基地，换塘不会改它：登记基地没有启用，装到哪口塘都收不到数据。"""
    if not _registered_base_active(tx, gateway_id):
        fail(
            "COLLECTION_REGISTERED_BASE_INACTIVE",
            "这个盒子当初接入的基地现在没有启用，装上也收不到数据，请联系平台",
            409,
        )


def _require_unfinished_at_home(tx, gateway_id, target_unit_id):
    """没装完的盒子只能在登记时那口塘接着装：装到别处就再也接不上了。"""
    home = tx.one("SELECT farm.gateway_unfinished_unit(%s) AS unit_id", (gateway_id,))["unit_id"]
    if home is None or str(home) == str(target_unit_id):
        return
    try:
        name = tx.resource("unit", home)["name"]
    except FarmError:
        name = "原来的塘或地块"  # 这个人看不到那口塘，不说名字
    fail(
        "COLLECTION_GATEWAY_UNFINISHED_ELSEWHERE",
        f"这台盒子还没装完，只能装在{name}。装完以后再换地方。",
        409,
    )


def _move_stations(tx, old):
    """更正一条换塘时另外放行的基地：原来登记的目标、搬之前所在的基地（以前的跨基地记录要能改对）。"""
    before = repo.current(
        tx,
        "GATEWAY",
        old["payload"]["gateway_id"],
        timeline.instant(old["occurred_at"]) - timedelta(microseconds=1),
    )
    stations = {str(old["payload"]["deployment"]["station_id"])}
    if before:
        stations.add(str(before["station_id"]))
    return stations


def _on_base(tx, unit_id):
    return bool(tx.one(
        "SELECT 1 AS found FROM farm.production_units WHERE organization_id=%s AND unit_id=%s"
        " AND unit_type='STATION'",
        (tx.org, unit_id),
    ))


def require_base_weather(tx, unit_id, devices):
    """基地上的盒子只接气象站。存设置时由迁移 145 的触发器查，用的是同一个判断。"""
    if tx.one("SELECT farm.base_box_refuses(%s,%s) AS refused", (unit_id, _json(devices)))["refused"]:
        fail("BASE_BOX_WEATHER_ONLY", m.BASE_BOX_WEATHER_ONLY, 409)


def _require_base_box(tx, gateway_id, chosen=None):
    """登记写完以后看结果：盒子现在在基地上的，设置里的、换过来还没存的都得是气象站。
    以前在基地上、现在不在的不看：现在的设置说明不了那时接着什么。chosen 是这次新选的地方，选基地的也要看。"""
    place = repo.current(tx, "GATEWAY", gateway_id)
    units = [(place or {}).get("unit_id"), chosen]
    unit_id = next((unit for unit in units if unit and _on_base(tx, unit)), None)
    if unit_id is None:
        return
    gap = configuration_gap(tx, gateway_id)
    config = repo.evidence(tx, gateway_id, gap["expected_revision"]).get("config") if gap["expected_revision"] else None
    gone = {item["asset_id"] for item in gap["remove"]}
    kept = [device for device in (config or {}).get("devices", []) if device["asset_id"] not in gone]
    require_base_weather(tx, unit_id, kept + [item["target_device"] for item in gap["add"]])


def _base_target(tx, gateway_id, position):
    """这台盒子能不能直接装在自己的基地上：要管整个基地；已经装在那里的、没装完的不给。"""
    if not _registered_base_active(tx, gateway_id):
        return None
    here = bool(position and position.get("unit_id")) and _on_base(tx, position["unit_id"])
    if here or tx.one("SELECT farm.gateway_unfinished_unit(%s) AS unit_id", (gateway_id,))["unit_id"]:
        return None
    for station_id in sorted(_box_stations(tx, gateway_id)):
        try:
            station = tx.resource("station", station_id)
        except FarmError:
            continue
        if station["status"] == "ACTIVE" and identity.can_write(tx, station_id):
            return {"station_id": station_id, "station_name": station["name"]}
    return None


def options(tx, kind, source_id=None, occurred_at=None, change_id=None):
    action = next((a for a, label in ACTIONS.items() if label == kind), None)
    if not action:
        fail("VALIDATION_FAILED", "未知操作", 422)
    repo.authorize(tx, action, write=True)
    when = timeline.instant(occurred_at or datetime.now(UTC))
    if source_id is None:
        return _source_options(tx, kind, when)
    original = None
    lookup_kind = kind
    if kind in {"CORRECT", "VOID", "REVIEW"}:
        original = repo.change(tx, change_id)
        repo.change_scope(tx, original, edit=kind != "REVIEW")
        if str(_source_id(original)) != str(source_id):
            fail()
        lookup_kind = original["change_kind"]
    device_kind = "SENSOR" if lookup_kind in {"TRANSFER", "REMOVE"} else "GATEWAY"
    row = _equipment_row(tx, device_kind, source_id)
    gateway_id = row["gateway_id"]
    proof = repo.gateway_scope(tx, gateway_id, write=True, when=when)
    if original and original["change_kind"] == "TRANSFER":
        gateway_id = original["payload"]["source_gateway_id"]
        repo.gateway_scope(tx, gateway_id, write=True)
        proof = repo.evidence(
            tx, gateway_id, original["payload"]["configuration_plan"]["source_config_revision"]
        )
    if kind == "TRANSFER":
        actual = repo.current(tx, "SENSOR", source_id, when)
        if not actual or actual.get("resolution_state") == "UNPROVEN":
            fail("COLLECTION_INSTALLATION_UNPROVEN", "该实际时间尚无探头接入登记", 409)
        gateway_id = str(actual["gateway_id"])
        repo.gateway_scope(tx, gateway_id, write=True)
        repo.gateway_scope(tx, gateway_id, write=True, when=when)
        proof = repo.asset_evidence(tx, source_id, when)
        row = {
            **row,
            "current_installation": actual,
            "current_deployment": _period_view(tx, repo.current(tx, "GATEWAY", gateway_id, when)),
            "expected": repo.expected(tx, _resources(("SENSOR", source_id), ("GATEWAY", gateway_id))),
        }
    source_position = repo.current(tx, "GATEWAY", gateway_id, when)
    source_zone = tx.one(
        "SELECT business_timezone FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
        (tx.org, source_position["station_id"] if source_position else proof["station_id"]),
    )
    source = {
        **row,
        "business_timezone": _source_timezone(tx, original)
        if original
        else source_zone["business_timezone"]
        if source_zone
        else None,
        "config_revision": proof["config_revision"],
        "source_gateway_id": str(gateway_id),
        "gateway_id": str(gateway_id),
        "buses": (proof.get("config") or {}).get("buses", []),
    }
    source["registration_candidates"] = _registration_candidates(tx, proof)
    scope, params = tx.scope_sql("unit", "u")
    # 更正时原来登记的目标要在清单里，才能只改时间
    kept = str(original["payload"].get("target_unit_id")) if original else None
    units = tx.all(
        "SELECT u.unit_id,u.station_id,u.code,u.name,u.area_value,u.area_unit,s.name AS "
        "station_name,ss.business_timezone FROM farm.production_units u JOIN iot.stations"
        " s ON s.station_id=u.station_id LEFT JOIN farm.site_settings ss ON "
        "ss.organization_id=u.organization_id AND ss.station_id=u.station_id WHERE "
        "u.organization_id=%s AND u.status='ACTIVE' AND (u.unit_type<>'STATION' OR u.unit_id::text=%s) AND ("
        + scope
        + ") ORDER BY u.station_id,u.code,u.unit_id LIMIT 1001",
        (tx.org, kept, *params),
    )
    _bounded_options(units)
    stations = _box_stations(tx, gateway_id)
    unit_stations = stations | (
        _move_stations(tx, original) if original and original["change_kind"] == "DEPLOY" else set()
    )
    units = [
        u
        for u in units
        if str(u["station_id"]) in unit_stations and identity.can_write(tx, u["station_id"])
    ]
    if not _registered_base_active(tx, gateway_id):
        # 不能装到别的塘；更正时只留原来那口，还能改时间
        units = [u for u in units if str(u["unit_id"]) == kept]
    gateways = []
    candidates = tx.all("SELECT value FROM farm.collection_gateway_catalog() value LIMIT 1001")
    _bounded_options(candidates)
    for candidate in candidates:
        value = candidate["value"]
        if repo.can_scope(
            lambda value=value: repo.gateway_scope(tx, value["gateway_id"], write=True, when=when)
        ) and (
            stations & _box_stations(tx, value["gateway_id"])
            # 以前的跨基地换盒：更正时原目标仍要在清单里，才能只改时间
            or original and str(original["payload"].get("target_gateway_id")) == str(value["gateway_id"])
        ):
            place = _period_view(tx, repo.current(tx, "GATEWAY", value["gateway_id"], when))
            gateways.append(
                {
                    "gateway_id": value["gateway_id"],
                    "name": value["name"],
                    "version": repo.state(tx, "GATEWAY", value["gateway_id"])["version"],
                    "config_revision": value["config_revision"],
                    "station_id": value["station_id"],
                    "unit_id": (place or {}).get("unit_id"),
                    "current_deployment": place,
                    "buses": (value.get("config") or {}).get("buses", []),
                    "registration_candidates": _registration_candidates(tx, value),
                }
            )
    if len(units) > 1000 or len(gateways) > 1000:
        fail("COLLECTION_OPTIONS_LIMIT", "候选过多，请先缩小授权范围", 409)
    required = (
        repo.change_resources(original) if original else {(e["kind"], e["id"]) for e in row["expected"]}
    )
    return {
        "kind": kind,
        "source_id": str(source_id),
        "occurred_at": when,
        "source": source,
        "expected": repo.expected(tx, required),
        "gateways": gateways,
        "units": units,
        "base_target": _base_target(tx, gateway_id, source_position) if kind == "DEPLOY" else None,
        "sensors": [],
        "change": {**_change_view(tx, original), **_editable_fields(original)} if original else None,
    }


def _source_timezone(tx, row):
    original = (
        tx.one(
            "SELECT * FROM farm.collection_changes WHERE organization_id=%s AND record_id=%s "
            "ORDER BY revision LIMIT 1",
            (tx.org, row["record_id"]),
        )
        or row
    )
    gateway_id = original["payload"].get("source_gateway_id") or original["payload"].get("gateway_id")
    if gateway_id is None:
        return None
    prior = timeline.at(
        [
            p
            for p in original["before_value"].get("deployments", [])
            if str(p["gateway_id"]) == str(gateway_id)
        ],
        original["occurred_at"],
    )
    station = prior["station_id"] if prior else repo.evidence(tx, gateway_id)["station_id"]
    value = tx.one(
        "SELECT business_timezone FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
        (tx.org, station),
    )
    return value["business_timezone"] if value else None


def _change_view(tx, row, *, full=False):
    reviews = tx.all(
        "SELECT review_id,reviewer_id,decision,reason,reviewed_at FROM "
        "farm.collection_reviews WHERE organization_id=%s AND change_id=%s ORDER BY "
        "reviewed_at DESC,review_id DESC",
        (tx.org, row["change_id"]),
    )
    status = (
        reviews[0]["decision"]
        if reviews
        else "PENDING"
        if row["review_requirement"] == "REQUIRED"
        else "EXEMPT"
    )
    result = {
        key: row[key]
        for key in (
            "change_id",
            "record_id",
            "revision",
            "operation",
            "change_kind",
            "occurred_at",
            "received_at",
            "submitted_by",
            "reason",
            "review_requirement",
            "attribution_revision",
        )
    }
    result.update(
        business_timezone=_source_timezone(tx, row),
        source_id=_source_id(row),
        review_status=status,
        discrepancy=_discrepancy(repo.current(tx, "SENSOR", row["payload"]["physical_asset_id"]))
        if row["payload"].get("physical_asset_id")
        else _discrepancy(None),
        expected=repo.expected(tx, repo.change_resources(row)),
        allowed_actions=[],
    )
    current = not tx.one(
        "SELECT 1 FROM farm.collection_changes WHERE supersedes_change_id=%s AND organization_id=%s",
        (row["change_id"], tx.org),
    )
    if current and row["operation"] != "VOID":
        editable = repo.can_scope(lambda row=row: repo.change_scope(tx, row, edit=True))
        for key in ("correct", "void"):
            if (
                editable
                and "collection." + key in tx.permissions()
                and row["change_kind"] in {"DEPLOY", "REGISTER", "TRANSFER"}
            ):
                result["allowed_actions"].append(ACTIONS[key])
    if (
        current
        and "collection.review" in tx.permissions()
        and row["review_requirement"] == "REQUIRED"
    ):
        result["allowed_actions"].append("REVIEW")
    if full:
        result.update(
            payload=row["payload"], before=row["before_value"], after=row["after_value"], reviews=reviews
        )
    return result


def changes(tx, gateway_id=None):
    """gateway_id：只要牵涉这台盒子的（换盒子的记录两台盒子都算）。"""
    identity.member(tx)
    tx.require("collection.read")
    rows = tx.page(
        "SELECT * FROM farm.collection_changes WHERE organization_id=%s "
        "AND (%s::text IS NULL OR resources @> jsonb_build_array(jsonb_build_object('kind','GATEWAY','id',%s::text)))"
        " ORDER BY received_at DESC,change_id DESC",
        (tx.org, *([None if gateway_id is None else str(gateway_id)] * 2)),
        id_key="change_id",
    )
    return {
        **items(rows),
        "items": [
            _change_view(tx, row)
            for row in rows
            if repo.can_scope(lambda row=row: repo.change_scope(tx, row))
        ],
    }


def change_detail(tx, identifier):
    repo.authorize(tx, "read")
    row = repo.change(tx, identifier, latest=False)
    repo.change_scope(tx, row, full=True)
    return _change_view(tx, row, full=True)


def _installations(tx, gateways=None):
    return tx.all(
        "SELECT p.* FROM farm.sensor_installation_periods p WHERE p.organization_id=%s "
        "AND p.version=(SELECT timeline_version FROM farm.collection_resources WHERE "
        "kind='SENSOR' AND id=p.physical_asset_id)"
        + (" AND p.gateway_id=ANY(%s::uuid[])" if gateways is not None else ""),
        (tx.org, list(gateways)) if gateways is not None else (tx.org,),
    )


def _snapshot(tx, resources):
    return {
        "resources": repo.expected(tx, resources),
        "deployments": [
            p
            for kind, identifier in resources
            if kind == "GATEWAY"
            for p in repo.periods(tx, kind, identifier)
        ],
        "installations": [
            p
            for kind, identifier in resources
            if kind == "SENSOR"
            for p in repo.periods(tx, kind, identifier)
        ],
    }


def _not_future(when):
    return min(timeline.instant(when), datetime.now(UTC))


def _write(
    tx,
    body,
    change_kind,
    payload,
    resources,
    *,
    old=None,
    operation="CREATE",
    generated=(),
    keep_control=False,
    occurred_at=None,
):
    if old:
        repo.change(tx, old["change_id"])
    states = repo.lock_and_compare(tx, body.expected, resources, generated=generated)
    before = _snapshot(tx, resources)
    when = occurred_at or getattr(body, "occurred_at", old["occurred_at"] if old else datetime.now(UTC))
    # 操作人的电脑可能快几分钟：登记在“将来”，写完再看设备还在老地方，收尾就漏了。请求内容不改，重发还对得上
    when = _not_future(when)
    recorded = repo.events(tx, resources)
    if change_kind in {"REGISTER", "TRANSFER"}:
        _reject_before_removal(recorded, payload["physical_asset_id"], when, old)
    scoped_units = set(payload.get("scope_unit_ids", []))
    scoped_stations = set(payload.get("scope_station_ids", []))
    for kind, identifier in resources:
        if kind == "GATEWAY":
            position = repo.current(tx, kind, identifier, when)
            if position:
                scoped_units.add(str(position["unit_id"]))
            else:
                scoped_stations.add(str(repo.evidence(tx, identifier)["station_id"]))
    if payload.get("target_unit_id"):
        scoped_units.add(str(payload["target_unit_id"]))
    for unit_id in scoped_units:
        owned = tx.resource("unit", unit_id)
        identity.station(tx, owned["station_id"], write=True)
    for station_id in scoped_stations:
        tx.resource("station", station_id)
        identity.station(tx, station_id, write=True)
    payload = {
        **payload,
        "scope_unit_ids": sorted(scoped_units),
        "scope_station_ids": sorted(scoped_stations),
    }
    change_id = uuid4()
    row = {
        "change_id": change_id,
        "organization_id": tx.org,
        "record_id": old["record_id"] if old else change_id,
        "revision": old["revision"] + 1 if old else 1,
        "supersedes_change_id": old["change_id"] if old else None,
        "operation": operation,
        "change_kind": change_kind,
        "occurred_at": when,
        "submitted_by": tx.actor,
        "original_author_id": old["original_author_id"] if old else tx.actor,
        "reason": body.reason,
        "payload": payload,
        "resources": [{"kind": k, "id": str(i)} for k, i in sorted(resources)],
        "review_requirement": "EXEMPT" if tx.membership()["is_reviewer"] else "REQUIRED",
    }
    history = recorded + [row]
    built = (
        {key: timeline.periods(history, *key) for key in resources}
        if change_kind not in {"CONTROL_PAUSE", "CONTROL_RECONFIRM"}
        else {}
    )
    new_installations = [
        {**p, "physical_asset_id": identifier}
        for (kind, identifier), values in built.items()
        if kind == "SENSOR"
        for p in values
    ]
    # 取下只会腾出地址，不用查占用
    if new_installations and change_kind != "REMOVE":
        gateways = {str(p["gateway_id"]) for p in new_installations}
        existing = [
            p
            for p in _installations(tx, gateways)
            if ("SENSOR", str(p["physical_asset_id"])) not in resources
        ]
        timeline.assert_addresses(new_installations, existing)

    after = {
        "resources": [
            {"kind": kind, "id": str(identifier), "version": states[(kind, str(identifier))]["version"] + 1}
            for kind, identifier in sorted(resources)
        ],
        "deployments": [],
        "installations": [],
    }
    for (kind, identifier), values in built.items():
        for value in values:
            target = {
                **value,
                "period_id": uuid4(),
                "organization_id": tx.org,
                "version": states[(kind, str(identifier))]["version"] + 1,
                "gateway_id" if kind == "GATEWAY" else "physical_asset_id": identifier,
            }
            after["deployments" if kind == "GATEWAY" else "installations"].append(target)
    tx.insert(
        "collection_changes",
        {
            **row,
            "payload": _json(payload),
            "resources": _json(row["resources"]),
            "before_value": _json(before),
            "after_value": _json(after),
        },
    )
    for (kind, identifier), state in states.items():
        generation = state["control_generation"] + (1 if kind == "GATEWAY" and not keep_control else 0)
        paused = not keep_control
        timeline_version = state["version"] + 1 if (kind, identifier) in built else state["timeline_version"]
        if state["version"] == 0:
            tx.insert(
                "collection_resources",
                {
                    "organization_id": tx.org,
                    "kind": kind,
                    "id": identifier,
                    "version": 1,
                    "timeline_version": timeline_version,
                    "control_generation": generation,
                    "control_paused": paused,
                },
            )
        else:
            updated = tx.one(
                "UPDATE farm.collection_resources SET "
                "version=version+1,timeline_version=%s,control_generation=%s,control_paused=%s,updated_at=clock_timestamp()"
                " WHERE organization_id=%s AND kind=%s AND id=%s AND version=%s RETURNING version",
                (timeline_version, generation, paused, tx.org, kind, identifier, state["version"]),
            )
            if not updated:
                fail("VERSION_CONFLICT", "设备版本已改变", 409)
    for key, table in (
        ("deployments", "gateway_deployment_periods"),
        ("installations", "sensor_installation_periods"),
    ):
        for value in after[key]:
            if key == "installations":
                value = {
                    **value,
                    "channel_instance_ids": _json(value["channel_instance_ids"]),
                    "discrepancy_codes": _json(value["discrepancy_codes"]),
                    "related_change_ids": _json(value["related_change_ids"]),
                }
            tx.insert(table, value)
    if change_kind == "DEPLOY":
        target = payload["target_unit_id"]
        same = operation == "VOID" or old and str(old["payload"]["target_unit_id"]) == str(target)
        _require_base_box(tx, payload["gateway_id"], None if same else target)
    elif change_kind == "REGISTER":
        _require_base_box(tx, payload["gateway_id"])
    elif change_kind == "TRANSFER":
        _require_base_box(tx, payload["source_gateway_id" if operation == "VOID" else "target_gateway_id"])
    gateways = sorted(identifier for kind, identifier in resources if kind == "GATEWAY")
    return {
        "change_id": change_id,
        "record_id": row["record_id"],
        "revision": row["revision"],
        "business_effect": "VOIDED" if operation == "VOID" else "POSTED",
        "records": [],
        "review_status": "EXEMPT" if row["review_requirement"] == "EXEMPT" else "PENDING",
        "attribution_revision": repo.attribution_revision(tx),
        "resources": after["resources"],
        "technical_sync": {identifier: _technical(tx, identifier) for identifier in gateways},
        "control": {identifier: _control(tx, identifier) for identifier in gateways},
        "configuration_plan": {
            "already_configured": payload["configuration_plan"].get("already_configured", False),
            "target_gateway_id": payload["target_gateway_id"],
            "target_technical_asset_id": payload["installation"]["technical_asset_id"]
            if payload["configuration_plan"].get("already_configured")
            else None,
        }
        if change_kind == "TRANSFER"
        else None,
    }


def _station_unit(tx, station_id):
    """直接装在基地上：要管整个基地；登记仍落在单元上，没有就建一个。"""
    station = tx.resource("station", station_id)
    identity.station(tx, station_id, write=True)
    if station["status"] != "ACTIVE":
        fail("VALIDATION_FAILED", "这个基地已停用", 422)
    return tx.one("SELECT farm.ensure_station_unit(%s) AS unit_id", (station_id,))["unit_id"]


def deploy(tx, identifier, body: m.DeploymentMove):
    repo.authorize(tx, "deploy", write=True)
    repo.gateway_scope(tx, identifier, write=True)
    repo.gateway_scope(tx, identifier, write=True, when=body.occurred_at)
    _reject_scrapped(tx, identifier)
    unit_id = body.target_unit_id or _station_unit(tx, body.target_station_id)
    target = tx.resource("unit", unit_id)
    identity.station(tx, target["station_id"], write=True)
    if target["status"] != "ACTIVE":
        fail("VALIDATION_FAILED", "目标塘或地块已停用", 422)
    resources = _resources(("GATEWAY", identifier))
    payload = {
        "gateway_id": str(identifier),
        "target_unit_id": str(unit_id),
        "deployment": {"station_id": str(target["station_id"]), "unit_id": str(unit_id)},
    }

    def apply():
        _require_same_base(tx, identifier, target["station_id"])
        _require_registered_base_active(tx, identifier)
        _require_unfinished_at_home(tx, identifier, unit_id)
        before = repo.current(tx, "GATEWAY", identifier)
        result = _write(tx, body, "DEPLOY", payload, resources)
        _after_move(tx, identifier, before, repo.current(tx, "GATEWAY", identifier), result["change_id"])
        return result

    return _command(tx, f"collection:deploy:{identifier}", body, apply)


def _after_move(tx, gateway_id, before, after, change_id):
    """盒子换了塘：原塘没有别的探头再测的水质预警关掉。装回（原来不在塘里）的，气象来源加回来；
    装回又撤销的，再去掉。先水质后气象，和预警引擎一轮的次序一致。"""
    if before and str((after or {}).get("unit_id")) != str(before["unit_id"]):
        why = ("DEVICE_MOVED", "盒子已换到别的塘或地块") if after else ("DEVICE_RETIRED", "盒子已不在塘或地块里")
        _close_water_alerts(tx, before, _metrics(tx, gateway_id), *why, change_id)
        if not after:
            _close_device_alerts(tx, gateway_id, *why, change_id)
    if after and not before:
        weather_points.probes_back(tx, gateway_id, _installed_on(tx, gateway_id).values())
    elif before and not after:
        for sensor_id in _installed_on(tx, gateway_id):
            weather_points.probe_gone(tx, gateway_id, sensor_id)


def _live_gateway_events(tx, gateway_id, kinds):
    """该盒子未被更正 / 作废覆盖的登记（逻辑头），只取指定类型。"""
    return [
        row
        for row in timeline.active_revisions(repo.events(tx, {("GATEWAY", str(gateway_id))}))
        if row["change_kind"] in kinds
    ]


def _reject_deploy_before_retire(tx, old):
    """换塘之后已有拆回 / 报废时不能再作废或更正这条换塘：否则时间线会丢掉拆回前的部署，盒子悄悄回到塘里。"""
    if old["change_kind"] != "DEPLOY":
        return
    gateway_id = old["payload"]["gateway_id"]
    deployed_at = timeline.instant(old["occurred_at"])
    if any(
        str(row["payload"].get("gateway_id")) == str(gateway_id)
        and timeline.instant(row["occurred_at"]) > deployed_at
        for row in _live_gateway_events(tx, gateway_id, {"RETIRE"})
    ):
        fail("COLLECTION_RETIRED_AFTER", "这个盒子在这次换位置之后已拆回或报废，不能再更正或作废这次换位置", 409)


def _reject_before_removal(recorded, sensor_id, when, old=None):
    """探头取下之前的登记不能再补、更正或撤销：重算会让探头回到盒子上，或改掉以前读数的归属。"""
    earliest = min(timeline.instant(value) for value in (when, old["occurred_at"] if old else when))
    if any(
        row["change_kind"] == "REMOVE"
        and str(row["payload"]["physical_asset_id"]) == str(sensor_id)
        and timeline.instant(row["occurred_at"]) >= earliest
        for row in timeline.active_revisions(recorded)
    ):
        fail("COLLECTION_PROBE_REMOVED", "这只探头后来已经取下，取下之前的登记不能再改", 409)


def _reject_retired(tx, identifier):
    """探头不能登记 / 换到已拆回或已报废的盒子上（盒子不在任何塘或地块，探头接上去也不会出数据）。"""
    if retirement(tx, identifier):
        fail("COLLECTION_GATEWAY_RETIRED", "盒子已拆回 / 报废，请先装到塘或地块再加探头或换探头", 409)


def _reject_scrapped(tx, identifier):
    if (retirement(tx, identifier) or {}).get("disposition") == "SCRAPPED":
        fail("COLLECTION_GATEWAY_SCRAPPED", "这个盒子已报废，不能再装到塘或地块，也不能拆回", 409)


def detach(tx, identifier, body: m.GatewayRetirement):
    """拆回：盒子连同探头离开所在塘（以后可以再装到塘），历史保留，网关认证不变。"""
    return _retire(tx, identifier, body, "DETACHED")


def scrap(tx, identifier, body: m.GatewayRetirement):
    """报废：盒子连同探头永久离开所在塘，历史保留，网关认证改为隔离（不能再上报）。"""
    return _retire(tx, identifier, body, "SCRAPPED")


def _retire(tx, identifier, body, disposition):
    repo.authorize(tx, "deploy", write=True)
    repo.gateway_scope(tx, identifier, write=True)
    repo.gateway_scope(tx, identifier, write=True, when=body.occurred_at)

    def apply():
        when = _not_future(body.occurred_at)
        _reject_scrapped(tx, identifier)
        recorded = [
            timeline.instant(row["occurred_at"])
            for row in _live_gateway_events(tx, identifier, {"DEPLOY", "REGISTER", "TRANSFER", "REMOVE"})
        ]
        if recorded and when <= max(recorded):
            # 早于最后一次登记的拆回会被之后的登记“盖过去”：报废了却仍显示在塘里，拆回提示成功却没离开
            last = max(recorded).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")
            fail(
                "COLLECTION_RETIRE_TOO_EARLY",
                f"时间要晚于这个盒子最后一次登记（{last}），请改成之后的时间",
                409,
            )
        position = repo.current(tx, "GATEWAY", identifier, when)
        if position is None and disposition == "DETACHED":
            fail("COLLECTION_GATEWAY_NOT_INSTALLED", "这个盒子在该时刻不在任何塘或地块，不需要拆回", 409)
        closed_plan = None
        if position and not position.get("basis_change_id"):
            # 只有登记计划、从没换过塘的盒子：把计划在拆回前的那段写成封口部署期，计划从此不再生效
            if not position.get("valid_from") or timeline.instant(position["valid_from"]) >= when:
                fail("COLLECTION_DEPLOYMENT_UNPROVEN", "实际时间早于这个盒子登记到塘或地块的时间", 409)
            closed_plan = {
                "station_id": str(position["station_id"]),
                "unit_id": str(position["unit_id"]),
                "valid_from": timeline.instant(position["valid_from"]).isoformat(),
                "assignment_basis": position.get("assignment_basis"),
            }
        resources = _resources(("GATEWAY", identifier))
        payload = {"gateway_id": str(identifier), "disposition": disposition, "closed_plan": closed_plan}
        probes = _probes_on(tx, identifier)
        result = _write(tx, body, "RETIRE", payload, resources, occurred_at=when)
        what = "盒子已" + ("报废" if disposition == "SCRAPPED" else "拆回")
        # 先水质、再设备离线、最后气象，和预警引擎一轮的次序一致：反了会和它互相等
        closed_water = _close_water_alerts(
            tx, position, _metrics(tx, identifier), "DEVICE_RETIRED", what, result["change_id"]
        )
        closed = _close_device_alerts(tx, identifier, "DEVICE_RETIRED", what, result["change_id"])
        for sensor_id in probes:
            weather_points.probe_gone(tx, identifier, sensor_id)
        quarantined = False
        if disposition == "SCRAPPED" and repo.evidence(tx, identifier)["auth_status"] == "ACTIVE":
            quarantined = _quarantine(tx, identifier, result["change_id"])
        return {
            **result,
            "disposition": disposition,
            "closed_alerts": closed,
            "closed_water_alerts": closed_water,
            "quarantined": quarantined,
        }

    # 检查都在 apply 里：重发同一请求时盒子已经不在塘里，先查就拿不到原结果。
    # 拆回与报废请求体相同：路由键带上去向，同一操作编号先拆回再报废不会被当成重放
    return _command(tx, f"collection:retire:{identifier}:{disposition.lower()}", body, apply)


def _probes_on(tx, gateway_id):
    """现在接在这台盒子上的探头，待核对的也算。"""
    return list(_installed_on(tx, gateway_id))


def _installed_on(tx, gateway_id):
    """{现在接在这台盒子上的探头: 设置里的设备号}。"""
    rows = tx.all(
        "SELECT physical_asset_id FROM farm.physical_sensor_assets WHERE organization_id=%s"
        " AND origin_gateway_id=%s UNION SELECT physical_asset_id FROM farm.sensor_channel_instances"
        " WHERE organization_id=%s AND gateway_id=%s ORDER BY 1",
        (tx.org, gateway_id, tx.org, gateway_id),
    )
    found = [(row["physical_asset_id"], repo.current(tx, "SENSOR", row["physical_asset_id"])) for row in rows]
    return {
        sensor_id: place.get("technical_asset_id")
        for sensor_id, place in found
        if place and str(place["gateway_id"]) == str(gateway_id)
    }


def _close_device_alerts(tx, gateway_id, closed_reason, what, change_id):
    """盒子离开塘、或一只探头都不剩以后不会再有新数据：它正在进行的“设备离线”预警随之关闭
    （预警引擎不会再评价它）。"""
    tx.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"alert-device:{tx.org}:{gateway_id}",)
    )
    rows = tx.all(
        """UPDATE farm.alerts SET condition='CLOSED',closed_reason=%s,revision=revision+1
        WHERE organization_id=%s AND kind='DEVICE' AND condition='ACTIVE' AND gateway_id=%s
        RETURNING alert_id""",
        (closed_reason, tx.org, gateway_id),
    )
    note = what + "，离线预警自动关闭"
    for row in rows:
        tx.execute(
            "INSERT INTO farm.alert_logs(organization_id,alert_id,at,kind,note,payload) "
            "VALUES(%s,%s,clock_timestamp(),'CLOSED',%s,%s)",
            (tx.org, row["alert_id"], note, _json({"reason": closed_reason, "change_id": change_id})),
        )
    return len(rows)


def _metrics(tx, gateway_id, sensor_id=None, asset_ref=None):
    """这台盒子（或其中一只探头）登记过的指标。"""
    rows = tx.all(
        "SELECT DISTINCT metric_code FROM farm.sensor_channel_instances"
        " WHERE organization_id=%s AND gateway_id=%s"
        + (" AND physical_asset_id=%s AND technical_asset_id=%s" if sensor_id else ""),
        (tx.org, gateway_id, *((sensor_id, asset_ref) if sensor_id else ())),
    )
    return {row["metric_code"] for row in rows}


def _measuring(tx, gateway_id, asset_refs):
    """这台盒子上这几只探头现在还在测的指标：按最新设置看，探头或通道停用的不算；
    刚换过来、还没存进设置的，按要存的那份看。"""
    gap = configuration_gap(tx, gateway_id)
    devices = (repo.evidence(tx, gateway_id, gap["expected_revision"]).get("config") or {}).get("devices", [])
    found = set()
    for device in [*devices, *(item["target_device"] for item in gap["add"])]:
        if device["asset_id"] not in asset_refs or device.get("enabled") is False:
            continue
        outputs = {output["channel_key"]: output["metric_code"] for output in device["template"]["outputs"]}
        found |= {outputs[c["channel_key"]] for c in device["channels"] if c.get("enabled", True)}
    return found


def configuration_gap(tx, gateway_id):
    """盒子最新设置和现在的登记差什么（迁移 143）。"""
    return tx.one("SELECT farm.collection_box_configuration_gap(%s) AS value", (gateway_id,))["value"]


def _close_water_alerts(tx, position, metrics, closed_reason, what, change_id):
    """探头或盒子离开一口塘后，没有别的探头再测的指标不会有新读数，预警引擎也不会关它：这里关掉。"""
    if not position or not metrics:
        return 0
    unit_id = str(position["unit_id"])
    active = tx.all(
        "SELECT alert_id,metric_code FROM farm.alerts WHERE organization_id=%s AND unit_id=%s"
        " AND kind='WATER' AND condition='ACTIVE' AND metric_code=ANY(%s::int[]) ORDER BY alert_id"
        " FOR UPDATE",
        (tx.org, unit_id, sorted(metrics)),
    )
    if not active:
        return 0
    others = {}
    for row in tx.all(
        "SELECT DISTINCT physical_asset_id FROM farm.sensor_channel_instances"
        " WHERE organization_id=%s AND metric_code=ANY(%s::int[])",
        (tx.org, [alert["metric_code"] for alert in active]),
    ):
        installed = repo.current(tx, "SENSOR", row["physical_asset_id"])
        if not installed or installed.get("resolution_state") == "UNPROVEN":
            continue
        box = repo.current(tx, "GATEWAY", installed["gateway_id"])
        if box and str(box["unit_id"]) == unit_id:
            others.setdefault(str(installed["gateway_id"]), set()).add(installed["technical_asset_id"])
    measured = set().union(*(_measuring(tx, gateway_id, refs) for gateway_id, refs in others.items()))
    closing = [str(alert["alert_id"]) for alert in active if alert["metric_code"] not in measured]
    for alert_id in closing:
        tx.execute(
            "UPDATE farm.alerts SET condition='CLOSED',closed_reason=%s,revision=revision+1"
            " WHERE organization_id=%s AND alert_id=%s",
            (closed_reason, tx.org, alert_id),
        )
        tx.execute(
            "INSERT INTO farm.alert_logs(organization_id,alert_id,at,kind,note,payload) "
            "VALUES(%s,%s,clock_timestamp(),'CLOSED',%s,%s)",
            (
                tx.org,
                alert_id,
                what + "，水质预警自动关闭",
                _json({"reason": closed_reason, "change_id": change_id}),
            ),
        )
    return len(closing)


def _quarantine(tx, gateway_id, change_id):
    try:
        changed = tx.one(
            "SELECT farm.collection_scrap_gateway(%s,%s) AS changed", (gateway_id, change_id)
        )["changed"]
    except psycopg.errors.RaiseException as error:
        if "GATEWAY_ACTIVE_SENSORS_PRESENT" in str(error):
            fail(
                "GATEWAY_ACTIVE_SENSORS_PRESENT",
                "这个盒子在旧版传感器登记里还有在用的传感器，请联系平台处理后再报废",
                409,
            )
        raise
    if not changed:
        # 读的时候还是在用，改的时候已不是：别人刚改过认证状态，整笔撤销让用户刷新重来
        fail("VERSION_CONFLICT", "盒子状态刚被改过，请刷新后重试", 409)
    return True


def _device(proof, asset_ref):
    device = next(
        (d for d in (proof.get("config") or {}).get("devices", []) if d["asset_id"] == asset_ref), None
    )
    if not device:
        fail("COLLECTION_CONFIG_UNPROVEN", "归档配置无法证明该探头", 409)
    return device


def _channels(tx, sensor_id, proof, device, *, new=False, previous=()):
    ids = []
    outputs = {o["channel_key"]: o for o in device["template"]["outputs"]}
    for index, channel in enumerate(device["channels"]):
        output = outputs[channel["channel_key"]]
        predecessor = next((p for p in previous if p["channel_key"] == channel["channel_key"]), None)
        values = {
            "channel_instance_id": uuid4(),
            "organization_id": tx.org,
            "physical_asset_id": sensor_id,
            "gateway_id": proof["gateway_id"],
            "technical_asset_id": device["asset_id"],
            "point_id": device["point_id"],
            "channel_id": "ch-" + uuid4().hex if new else channel["channel_id"],
            "binding_revision": 1 if new else channel["binding_revision"],
            "config_revision": proof["config_revision"] + 1 if new else proof["config_revision"],
            "config_hash": None if new else proof["config_hash"],
            "metric_code": output["metric_code"],
            "channel_key": channel["channel_key"],
            "unit": output.get("unit"),
            "semantic": _json(timeline.channel_semantic(proof["config"], device, channel)),
            "predecessor_id": predecessor["channel_instance_id"] if predecessor else None,
            "created_by": tx.actor,
        }
        existing = (
            tx.one(
                "SELECT * FROM farm.sensor_channel_instances WHERE organization_id=%s AND "
                "physical_asset_id=%s AND gateway_id=%s AND channel_id=%s AND binding_revision=%s "
                "AND config_revision<=%s ORDER BY config_revision DESC LIMIT 1",
                (
                    tx.org,
                    sensor_id,
                    proof["gateway_id"],
                    values["channel_id"],
                    values["binding_revision"],
                    proof["config_revision"],
                ),
            )
            if not new
            else None
        )
        if existing and existing["semantic"] == timeline.channel_semantic(proof["config"], device, channel):
            ids.append(str(existing["channel_instance_id"]))
        else:
            ids.append(str(tx.insert("sensor_channel_instances", values)["channel_instance_id"]))
        if new:
            device["channels"][index] = {
                **channel,
                "channel_id": values["channel_id"],
                "binding_revision": values["binding_revision"],
            }
    return ids


def _channel_links(previous, device, channels):
    # 归档规范可能按channel_id排序；对应关系按输出键，不依赖两盒数组顺序。
    sources = {p["channel_key"]: p for p in previous}
    return [
        {
            "source_instance_id": str(sources[channel["channel_key"]]["channel_instance_id"]),
            "target_instance_id": target_id,
        }
        for channel, target_id in zip(device["channels"], channels, strict=True)
    ]


def register(tx, body: m.SensorRegistration):
    repo.authorize(tx, "register", write=True)
    repo.gateway_scope(tx, body.gateway_id, write=True)
    repo.gateway_scope(tx, body.gateway_id, write=True, when=body.occurred_at)
    _reject_retired(tx, body.gateway_id)
    proof = repo.evidence(tx, body.gateway_id, body.config_revision)
    device = _device(proof, body.technical_asset_id)

    def apply():
        existing_asset = tx.one(
            "SELECT * FROM farm.physical_sensor_assets WHERE organization_id=%s "
            "AND origin_gateway_id=%s AND origin_technical_asset_id=%s",
            (tx.org, body.gateway_id, body.technical_asset_id),
        )
        sensor_id = existing_asset["physical_asset_id"] if existing_asset else uuid4()
        generated = set() if existing_asset else {("SENSOR", str(sensor_id))}
        resources = _resources(("GATEWAY", body.gateway_id), ("SENSOR", sensor_id))
        repo.lock_and_compare(tx, body.expected, resources, generated=generated)
        if existing_asset:
            if body.physical_asset_id != sensor_id:
                fail("COLLECTION_ASSET_ALREADY_REGISTERED", "请明确选择已有实物身份后恢复登记", 409)
            repo.sensor_scope(tx, sensor_id, write=True)
            if repo.current(tx, "SENSOR", sensor_id) or repo.current(
                tx, "SENSOR", sensor_id, body.occurred_at
            ):
                fail("COLLECTION_ASSET_ALREADY_INSTALLED", "这支实物仍有有效接入，不能从原盒直接接管", 409)
        elif body.physical_asset_id is not None:
            fail("COLLECTION_CONFIG_UNPROVEN", "所选实物与该原盒归档身份不一致", 409)
        else:
            tx.insert(
                "physical_sensor_assets",
                {
                    "physical_asset_id": sensor_id,
                    "organization_id": tx.org,
                    "name": body.name or body.technical_asset_id,
                    "origin_gateway_id": body.gateway_id,
                    "origin_config_revision": body.config_revision,
                    "origin_technical_asset_id": body.technical_asset_id,
                    "registered_by": tx.actor,
                },
            )
        channels = _channels(tx, sensor_id, proof, device)
        payload = {
            "gateway_id": str(body.gateway_id),
            "physical_asset_id": str(sensor_id),
            "installation": {
                "gateway_id": str(body.gateway_id),
                "technical_asset_id": body.technical_asset_id,
                "point_id": device["point_id"],
                "bus_id": device["bus_id"],
                "modbus_address": device["modbus_address"],
                "channel_instance_ids": channels,
            },
        }
        response = _write(tx, body, "REGISTER", payload, resources, generated=generated)
        return {**response, "physical_asset_id": sensor_id}

    return _command(tx, "collection:register", body, apply)


def _existing_target(tx, sensor_id, source_device, proof, asset_ref, bus_id, address):
    device = _device(proof, asset_ref)
    if device["bus_id"] != bus_id or device["modbus_address"] != address:
        fail("VALIDATION_FAILED", "目标总线和地址须与所确认的归档探头一致", 422)
    source_outputs = {
        o["channel_key"]: (o["metric_code"], o["unit"])
        for o in source_device["template"]["outputs"]
        if o["channel_key"] in {c["channel_key"] for c in source_device["channels"]}
    }
    target_outputs = {
        o["channel_key"]: (o["metric_code"], o["unit"])
        for o in device["template"]["outputs"]
        if o["channel_key"] in {c["channel_key"] for c in device["channels"]}
    }
    if source_outputs != target_outputs:
        fail("COLLECTION_OUTPUTS_INCOMPATIBLE", "目标探头已发布输出与源实物不兼容，不能确认是同一支", 409)
    if not tx.one(
        "SELECT farm.collection_configured_asset_proven(%s,%s,%s) AS allowed",
        (proof["gateway_id"], proof["config_revision"], asset_ref),
    )["allowed"]:
        fail("COLLECTION_CONFIG_UNPROVEN", "目标探头缺少已发布模板和可信通道配置证据", 409)
    if tx.one(
        "SELECT 1 FROM farm.physical_sensor_assets WHERE organization_id=%s AND origin_gateway_id=%s "
        "AND origin_technical_asset_id=%s AND physical_asset_id<>%s UNION ALL SELECT 1 FROM "
        "farm.sensor_channel_instances WHERE organization_id=%s AND gateway_id=%s "
        "AND technical_asset_id=%s AND physical_asset_id<>%s LIMIT 1",
        (
            tx.org,
            proof["gateway_id"],
            asset_ref,
            sensor_id,
            tx.org,
            proof["gateway_id"],
            asset_ref,
            sensor_id,
        ),
    ):
        fail("COLLECTION_TARGET_ASSET_ASSIGNED", "目标探头已属于另一实物身份，不能自动合并或接管", 409)
    return deepcopy(device)


def _transfer_payload(tx, sensor_id, body):
    source = repo.current(tx, "SENSOR", sensor_id, body.occurred_at)
    if not source or source.get("resolution_state") == "UNPROVEN":
        fail("COLLECTION_INSTALLATION_UNPROVEN", "该时刻尚无明确探头接入关系", 409)
    if str(source["gateway_id"]) == str(body.target_gateway_id):
        fail("VALIDATION_FAILED", "探头已接入所选盒子", 422)
    repo.gateway_scope(tx, source["gateway_id"], write=True)
    repo.gateway_scope(tx, source["gateway_id"], write=True, when=body.occurred_at)
    repo.gateway_scope(tx, body.target_gateway_id, write=True)
    repo.gateway_scope(tx, body.target_gateway_id, write=True, when=body.occurred_at)
    if not repo.current(tx, "GATEWAY", body.target_gateway_id, body.occurred_at):
        fail("COLLECTION_DEPLOYMENT_UNPROVEN", "目标盒子在该时刻尚未登记所在的塘或地块", 409)
    old_proof = repo.evidence(tx, source["gateway_id"], body.source_config_revision)
    original = _device(old_proof, source["technical_asset_id"])
    instances = repo.installation_channels(tx, source, old_proof, original)
    source = {**source, "channel_instance_ids": [str(c["channel_instance_id"]) for c in instances]}
    target = repo.evidence(tx, body.target_gateway_id, body.target_config_revision)
    buses = (target.get("config") or {}).get("buses", [])
    if not any(b["bus_id"] == body.target_bus_id for b in buses):
        fail("COLLECTION_BUS_UNPROVEN", "目标盒子无该总线配置", 409)
    if body.target_technical_asset_id:
        device = _existing_target(
            tx,
            sensor_id,
            original,
            target,
            body.target_technical_asset_id,
            body.target_bus_id,
            body.target_modbus_address,
        )
        return source, target, device, instances
    if any(
        d["bus_id"] == body.target_bus_id and d["modbus_address"] == body.target_modbus_address
        for d in target["config"].get("devices", [])
    ):
        fail("COLLECTION_ADDRESS_CONFLICT", "目标总线地址已被归档配置占用", 409)
    previous = instances
    new_device = {
        **deepcopy(original),
        "asset_id": "asset-" + uuid4().hex,
        "point_id": str(uuid4()),
        "bus_id": body.target_bus_id,
        "modbus_address": body.target_modbus_address,
    }
    return source, target, new_device, previous


def _canonical_plan_device(device):
    """与normal canonical_spec一致的分离副本；不能改变CI与前驱生成顺序。"""
    result = deepcopy(device)
    result["channels"] = sorted(result["channels"], key=lambda channel: channel["channel_id"])
    result["template"]["outputs"] = sorted(
        result["template"]["outputs"], key=lambda output: output["channel_key"]
    )
    if "blocks" in result["template"]:
        result["template"]["blocks"] = sorted(
            result["template"]["blocks"], key=lambda block: block["block_id"]
        )
    return result


def _require_same_box_base(tx, source_gateway_id, target_gateway_id):
    """探头换盒：两台盒子现在要在同一个基地。"""
    position = repo.current(tx, "GATEWAY", target_gateway_id) or repo.evidence(tx, target_gateway_id)
    _require_same_base(tx, source_gateway_id, position["station_id"])


def _after_leaving(tx, left, what):
    """探头离开一台盒子以后的收尾。left：[(探头, 原来那段安装, 原盒子的位置, 登记编号)]。
    先全部水质、再设备离线、最后气象，和预警引擎一轮的次序一致：反了会和它互相等。"""
    closed = 0
    for sensor_id, installed, position, change_id in sorted(
        left, key=lambda item: str((item[2] or {}).get("unit_id"))
    ):
        metrics = _metrics(tx, installed["gateway_id"], sensor_id, installed["technical_asset_id"])
        closed += _close_water_alerts(tx, position, metrics, "PROBE_REMOVED", what, change_id)
    for gateway_id, change_id in sorted({str(item[1]["gateway_id"]): item[3] for item in left}.items()):
        if not _probes_on(tx, gateway_id):
            _close_device_alerts(tx, gateway_id, "PROBE_REMOVED", what, change_id)
    for sensor_id, installed, _, _ in left:
        weather_points.probe_gone(tx, installed["gateway_id"], sensor_id)
    return closed


def transfer(tx, sensor_id, body: m.SensorTransfer):
    repo.authorize(tx, "transfer", write=True)
    repo.sensor_scope(tx, sensor_id, write=True)
    repo.gateway_scope(tx, body.target_gateway_id, write=True)
    _reject_retired(tx, body.target_gateway_id)
    return _command(
        tx,
        f"collection:transfer:{sensor_id}",
        body,
        lambda: register_transfers(tx, [(sensor_id, body)])[0],
    )


def register_transfers(tx, moves):
    """登记一批换盒，同一个事务。moves：[(探头, SensorTransfer)]。权限和操作编号由调用方管。"""
    results, left = [], []
    for sensor_id, body in moves:
        source, target, device, previous = _transfer_payload(tx, sensor_id, body)
        resources = _resources(
            ("SENSOR", sensor_id), ("GATEWAY", source["gateway_id"]), ("GATEWAY", body.target_gateway_id)
        )
        repo.lock_and_compare(tx, body.expected, resources)
        _require_same_box_base(tx, source["gateway_id"], body.target_gateway_id)
        channels = _channels(
            tx, sensor_id, target, device, new=body.target_technical_asset_id is None, previous=previous
        )
        payload = {
            "physical_asset_id": str(sensor_id),
            "source_gateway_id": str(source["gateway_id"]),
            "source_installation": serializable(source),
            "target_gateway_id": str(body.target_gateway_id),
            "installation": {
                "gateway_id": str(body.target_gateway_id),
                "technical_asset_id": device["asset_id"],
                "point_id": device["point_id"],
                "bus_id": body.target_bus_id,
                "modbus_address": body.target_modbus_address,
                "channel_instance_ids": channels,
            },
            "channel_links": _channel_links(previous, device, channels),
            "configuration_plan": {
                "source_config_revision": body.source_config_revision,
                "target_config_revision": body.target_config_revision,
                "already_configured": body.target_technical_asset_id is not None,
                "target_device": _canonical_plan_device(device),
                "requires_configuration_permission": True,
            },
        }
        position = repo.current(tx, "GATEWAY", source["gateway_id"])
        result = _write(tx, body, "TRANSFER", payload, resources)
        results.append(result)
        left.append((sensor_id, source, position, result["change_id"]))
    _after_leaving(tx, left, "探头已换到别的盒子")
    return results


def reject_just_registered(tx, sensor_id, when, what):
    """以前存下的登记可能比现在晚几分钟（手机时间不准）：那一刻还没到，再记一条就排不出先后。"""
    if any(
        row["change_kind"] in {"REGISTER", "TRANSFER", "REMOVE"}
        and timeline.instant(row["occurred_at"]) >= when
        for row in timeline.active_revisions(repo.events(tx, {("SENSOR", str(sensor_id))}))
    ):
        fail("COLLECTION_PERIOD_CONFLICT", f"这只探头刚登记过，请过几分钟再{what}", 409)


def _closed_plan(tx, sensor_id, installed):
    """只有登记计划的探头：取下前那段写成封口安装期。起点取最早一次计划、通道取全部，
    标定前后、离线补传的读数归属才都不变（当前归属只给最后一版设置的）。"""
    span = repo.probe_plan_span(tx, sensor_id)
    if not span or str(span["gateway_id"]) != str(installed["gateway_id"]):
        fail("COLLECTION_INSTALLATION_UNPROVEN", "这只探头没有可核对的安装登记", 409)
    return {
        **{
            key: installed[key]
            for key in ("gateway_id", "technical_asset_id", "point_id", "bus_id", "modbus_address")
        },
        "channel_instance_ids": span["channel_instance_ids"],
        "valid_from": span["valid_from"],
    }


def remove(tx, sensor_id, body: m.SensorRemoval):
    """取下探头：只登记，历史保留，不动盒子设置。不能更正或撤销；装回去按新登记算。"""
    repo.authorize(tx, "transfer", write=True)
    repo.sensor_scope(tx, sensor_id, write=True)

    def apply():
        installed = repo.current(tx, "SENSOR", sensor_id)
        if not installed:
            fail("COLLECTION_PROBE_REMOVED", "这只探头已经不在盒子上", 409)
        if installed.get("resolution_state") == "UNPROVEN":
            fail("COLLECTION_INSTALLATION_UNPROVEN", "这只探头的安装记录待核对，请先核对再取下", 409)
        gateway_id = str(installed["gateway_id"])
        resources = _resources(("SENSOR", sensor_id), ("GATEWAY", gateway_id))
        repo.lock_and_compare(tx, body.expected, resources)
        when = datetime.now(UTC)
        reject_just_registered(tx, sensor_id, when, "取下")
        position = repo.current(tx, "GATEWAY", gateway_id, when)
        payload = {
            "physical_asset_id": str(sensor_id),
            "gateway_id": gateway_id,
            "installation": serializable(installed),
            "reason_code": body.reason_code,
            "closed_plan": None
            if installed.get("basis_change_id")
            else _closed_plan(tx, sensor_id, installed),
        }
        result = _write(tx, body, "REMOVE", payload, resources, occurred_at=when)
        closed = _after_leaving(tx, [(sensor_id, installed, position, result["change_id"])], "探头已取下")
        return {**result, "closed_water_alerts": closed}

    return _command(tx, f"collection:remove:{sensor_id}", body, apply)


def _rewrite(tx, body, old, payload, operation):
    """更正 / 撤销换塘：写完再看盒子落到哪口塘，是已停用的就整笔撤销，免得把时间线推算再写一遍。"""
    gateway_id = payload["gateway_id"]
    before = repo.current(tx, "GATEWAY", gateway_id)
    result = _write(tx, body, "DEPLOY", payload, repo.change_resources(old), old=old, operation=operation)
    after = repo.current(tx, "GATEWAY", gateway_id)
    if (
        after
        and str(after["unit_id"]) != str((before or {}).get("unit_id"))
        and tx.resource("unit", after["unit_id"])["status"] != "ACTIVE"
    ):
        fail("COLLECTION_TARGET_UNIT_INACTIVE", "这样改后盒子会落到已停用的塘或地块，请直接换到别的", 409)
    _after_move(tx, gateway_id, before, after, result["change_id"])
    return result


def correct(tx, identifier, body: m.ChangeCorrection):
    repo.authorize(tx, "correct", write=True)
    old = repo.change(tx, identifier, latest=False)
    repo.change_scope(tx, old, edit="correct")
    if old["operation"] == "VOID" or old["change_kind"] not in {"DEPLOY", "REGISTER", "TRANSFER"}:
        fail("VALIDATION_FAILED", "这项登记不能更正", 422)
    _reject_deploy_before_retire(tx, old)
    resources = repo.change_resources(old)
    payload = dict(old["payload"])
    if old["change_kind"] == "DEPLOY":
        if any(
            getattr(body, key) is not None
            for key in (
                "target_gateway_id",
                "target_bus_id",
                "target_modbus_address",
                "source_config_revision",
                "target_config_revision",
                "target_technical_asset_id",
            )
        ):
            fail("VALIDATION_FAILED", "换位置更正不能包含探头接入字段", 422)
        target = tx.resource("unit", body.target_unit_id or payload["target_unit_id"])
        identity.station(tx, target["station_id"], write=True)
        if target["status"] != "ACTIVE":
            fail("VALIDATION_FAILED", "目标塘或地块已停用", 422)
        payload.update(
            target_unit_id=str(target["unit_id"]),
            deployment={"station_id": str(target["station_id"]), "unit_id": str(target["unit_id"])},
        )

        def apply_move_correction():
            if str(target["station_id"]) not in _move_stations(tx, old):
                _require_same_base(tx, payload["gateway_id"], target["station_id"])
            if str(target["unit_id"]) != str(old["payload"]["target_unit_id"]):
                _require_registered_base_active(tx, payload["gateway_id"])
                _require_unfinished_at_home(tx, payload["gateway_id"], target["unit_id"])
            return _rewrite(tx, body, old, payload, "CORRECT")

        return _command(tx, f"collection:correct:{identifier}", body, apply_move_correction)
    elif old["change_kind"] == "REGISTER":
        if any(
            getattr(body, key) is not None
            for key in (
                "target_unit_id",
                "target_gateway_id",
                "target_bus_id",
                "target_modbus_address",
                "source_config_revision",
                "target_config_revision",
                "target_technical_asset_id",
            )
        ):
            fail("VALIDATION_FAILED", "注册只可更正实际时间，原技术身份不可替换", 422)
    else:
        if body.target_unit_id is not None:
            fail("VALIDATION_FAILED", "探头所在的塘或地块由盒子部署决定", 422)
        new_gateway = body.target_gateway_id or payload["target_gateway_id"]
        same_target = str(new_gateway) == str(payload["target_gateway_id"])
        same_bus = body.target_bus_id is None or body.target_bus_id == payload["installation"]["bus_id"]
        same_address = (
            body.target_modbus_address is None
            or body.target_modbus_address == payload["installation"]["modbus_address"]
        )
        same_asset = (
            body.target_technical_asset_id is None
            or body.target_technical_asset_id == payload["installation"]["technical_asset_id"]
        )
        if same_target and same_bus and same_address and same_asset:
            return _command(
                tx,
                f"collection:correct:{identifier}",
                body,
                lambda: _write(tx, body, "TRANSFER", payload, resources, old=old, operation="CORRECT"),
            )

        repo.gateway_scope(tx, new_gateway, write=True)
        resources.add(("GATEWAY", str(new_gateway)))
        original_source = payload.get("source_installation")
        if original_source is None:
            original_source = timeline.at(old["before_value"]["installations"], old["occurred_at"])
        if not original_source or str(original_source["gateway_id"]) != str(payload["source_gateway_id"]):
            fail("COLLECTION_INSTALLATION_UNPROVEN", "原登记缺少源探头接入依据", 409)
        if str(new_gateway) == str(original_source["gateway_id"]):
            fail("VALIDATION_FAILED", "目标仍为原盒子；没有发生换盒时应撤销原登记", 422)
        if (
            body.source_config_revision is not None
            and body.source_config_revision != payload["configuration_plan"]["source_config_revision"]
        ):
            fail("VALIDATION_FAILED", "更正不能替换原源配置证据", 422)
        target_revision = body.target_config_revision
        if target_revision is None:
            if str(new_gateway) != str(payload["target_gateway_id"]):
                fail("COLLECTION_CONFIG_UNPROVEN", "更换目标盒须重新读取目标配置版本", 409)
            target_revision = payload["configuration_plan"]["target_config_revision"]
        target_proof = repo.evidence(tx, new_gateway, target_revision)
        if repo.evidence(tx, new_gateway)["config_revision"] != target_revision:
            fail("VERSION_CONFLICT", "目标盒采集配置已有新版本", 409)
        if not repo.current(tx, "GATEWAY", new_gateway, body.occurred_at):
            fail("COLLECTION_DEPLOYMENT_UNPROVEN", "目标盒在该实际时间无部署依据", 409)
        bus = body.target_bus_id or payload["installation"]["bus_id"]
        address = body.target_modbus_address or payload["installation"]["modbus_address"]
        if not any(b["bus_id"] == bus for b in (target_proof.get("config") or {}).get("buses", [])):
            fail("COLLECTION_BUS_UNPROVEN", "目标总线缺少归档配置证据", 409)
        if body.target_technical_asset_id is None and any(
            d["bus_id"] == bus and d["modbus_address"] == address
            for d in target_proof["config"].get("devices", [])
        ):
            fail("COLLECTION_ADDRESS_CONFLICT", "目标总线地址已被归档配置占用", 409)
        original_proof = repo.evidence(
            tx, original_source["gateway_id"], payload["configuration_plan"]["source_config_revision"]
        )
        original_device = _device(original_proof, original_source["technical_asset_id"])
        previous = tx.all(
            "SELECT * FROM farm.sensor_channel_instances WHERE organization_id=%s AND "
            "channel_instance_id=ANY(%s::uuid[])",
            (tx.org, original_source["channel_instance_ids"]),
        )

        def apply_transfer_correction():
            repo.lock_and_compare(tx, body.expected, resources)
            if not same_target:
                _require_same_box_base(tx, original_source["gateway_id"], new_gateway)
            if body.target_technical_asset_id is not None:
                device = _existing_target(
                    tx,
                    payload["physical_asset_id"],
                    original_device,
                    target_proof,
                    body.target_technical_asset_id,
                    bus,
                    address,
                )
            else:
                device = {
                    **deepcopy(original_device),
                    "asset_id": "asset-" + uuid4().hex,
                    "point_id": str(uuid4()),
                    "bus_id": bus,
                    "modbus_address": address,
                }
            channels = _channels(
                tx,
                payload["physical_asset_id"],
                target_proof,
                device,
                new=body.target_technical_asset_id is None,
                previous=previous,
            )
            updated = {
                **payload,
                "target_gateway_id": str(new_gateway),
                "source_installation": serializable(original_source),
                "installation": {
                    "gateway_id": str(new_gateway),
                    "technical_asset_id": device["asset_id"],
                    "point_id": device["point_id"],
                    "bus_id": bus,
                    "modbus_address": address,
                    "channel_instance_ids": channels,
                },
                "channel_links": _channel_links(previous, device, channels),
                "configuration_plan": {
                    **payload["configuration_plan"],
                    "target_config_revision": target_revision,
                    "already_configured": body.target_technical_asset_id is not None,
                    "target_device": _canonical_plan_device(device),
                    "requires_configuration_permission": True,
                },
            }
            return _write(tx, body, "TRANSFER", updated, resources, old=old, operation="CORRECT")

        return _command(tx, f"collection:correct:{identifier}", body, apply_transfer_correction)

    return _command(
        tx,
        f"collection:correct:{identifier}",
        body,
        lambda: _write(tx, body, old["change_kind"], payload, resources, old=old, operation="CORRECT"),
    )


def void(tx, identifier, body: m.ChangeVoid):
    repo.authorize(tx, "void", write=True)
    old = repo.change(tx, identifier, latest=False)
    repo.change_scope(tx, old, edit="void")
    if old["operation"] == "VOID" or old["change_kind"] not in {"DEPLOY", "REGISTER", "TRANSFER"}:
        fail("VALIDATION_FAILED", "这项登记不能撤销", 422)
    _reject_deploy_before_retire(tx, old)

    def apply():
        if old["change_kind"] == "DEPLOY":
            return _rewrite(tx, body, old, old["payload"], "VOID")
        result = _write(
            tx,
            body,
            old["change_kind"],
            old["payload"],
            repo.change_resources(old),
            old=old,
            operation="VOID",
        )
        if old["change_kind"] == "TRANSFER":
            back = repo.current(tx, "SENSOR", old["payload"]["physical_asset_id"])
            if back and str(back["gateway_id"]) == str(old["payload"]["source_gateway_id"]):
                weather_points.probes_back(tx, back["gateway_id"], [back["technical_asset_id"]])
        return result

    return _command(tx, f"collection:void:{identifier}", body, apply)


def review(tx, identifier, body: m.ChangeReview):
    repo.authorize(tx, "review", write=True)
    old = repo.change(tx, identifier, latest=False)
    repo.change_scope(tx, old)
    if old["review_requirement"] != "REQUIRED":
        fail("SCOPE_FORBIDDEN", "这条登记不需要复核", 403)

    def apply():
        repo.change(tx, old["change_id"])
        repo.lock_and_compare(tx, body.expected, repo.change_resources(old))
        row = tx.insert(
            "collection_reviews",
            {
                "organization_id": tx.org,
                "change_id": old["change_id"],
                "reviewer_id": tx.actor,
                "decision": body.decision,
                "reason": body.reason,
            },
        )
        return {
            "change_id": old["change_id"],
            "record_id": old["record_id"],
            "revision": old["revision"],
            "review_status": body.decision,
            "review_id": row["review_id"],
            "business_effect": "VOIDED" if old["operation"] == "VOID" else "POSTED",
            "resources": repo.expected(tx, repo.change_resources(old)),
            "attribution_revision": repo.attribution_revision(tx),
            "technical_sync": {
                identifier: _technical(tx, identifier)
                for kind, identifier in repo.change_resources(old)
                if kind == "GATEWAY"
            },
            "control": {
                identifier: _control(tx, identifier)
                for kind, identifier in repo.change_resources(old)
                if kind == "GATEWAY"
            },
            "records": [],
        }

    return _command(tx, f"collection:review:{identifier}", body, apply)


def pause(tx, identifier, body: m.ControlPause):
    repo.authorize(tx, "control_pause", write=True)
    repo.gateway_scope(tx, identifier, write=True)
    return _command(
        tx,
        f"collection:pause:{identifier}",
        body,
        lambda: _write(
            tx, body, "CONTROL_PAUSE", {"gateway_id": str(identifier)}, _resources(("GATEWAY", identifier))
        ),
    )


def reconfirm(tx, identifier, body: m.ControlReconfirmation):
    repo.authorize(tx, "control_reconfirm", write=True)
    repo.gateway_scope(tx, identifier, write=True)

    def apply():
        resources = _resources(("GATEWAY", identifier))
        repo.lock_and_compare(tx, body.expected, resources)
        fresh = repo.control_context(tx, identifier)
        if fresh.get("attribution_state") == "UNPROVEN":
            fail("COLLECTION_SOURCE_TIMELINE_CONFLICT", "移接来源待核对，请先更正相关登记", 409)
        if fresh.get("unit_id") and tx.resource("unit", fresh["unit_id"])["status"] != "ACTIVE":
            fail("VALIDATION_FAILED", "当前塘或地块已停用，不能重新启用控制关系", 422)
        if not fresh.get("deployment_period_id") or any(
            str(fresh[key]) != str(value)
            for key, value in (
                ("control_generation", body.generation),
                ("deployment_version", body.deployment_version),
                ("unit_id", body.unit_id),
                ("equipment_set_hash", body.equipment_set_hash),
            )
        ):
            fail("VERSION_CONFLICT", "部署或设备集合已变化，请重新确认", 409)
        response = _write(
            tx, body, "CONTROL_RECONFIRM", {"gateway_id": str(identifier)}, resources, keep_control=True
        )
        tx.insert(
            "collection_control_confirmations",
            {
                "organization_id": tx.org,
                "gateway_id": identifier,
                "generation": body.generation,
                "deployment_version": body.deployment_version,
                "unit_id": body.unit_id,
                "equipment_set_hash": body.equipment_set_hash,
                "change_id": response["change_id"],
                "confirmed_by": tx.actor,
            },
        )
        response["control"] = {str(identifier): _control(tx, identifier)}
        return response

    return _command(tx, f"collection:reconfirm:{identifier}", body, apply)
