"""不可变登记生成有效区间；不按上传时间归属，不修改原始采样。"""

from datetime import UTC, datetime

from .repository import fail


def instant(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
        if not isinstance(parsed, datetime) or parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        fail("VALIDATION_FAILED", "实际时间无效或缺少时区", 422)


def active_revisions(rows):
    """更正/撤销只改变其逻辑操作；其它后续登记仍保留。"""
    latest = {}
    for row in rows:
        key = str(row["record_id"])
        if key not in latest or row["revision"] > latest[key]["revision"]:
            latest[key] = row
    return [row for row in latest.values() if row["operation"] != "VOID"]


def periods(rows, kind, identifier, *, initial=None):
    selected = []
    for row in active_revisions(rows):
        payload = row["payload"]
        match = (
            kind == "GATEWAY"
            and row["change_kind"] in {"DEPLOY", "RETIRE"}
            and str(payload["gateway_id"]) == str(identifier)
        ) or (
            kind == "SENSOR"
            and row["change_kind"] in {"REGISTER", "TRANSFER", "REMOVE"}
            and str(payload["physical_asset_id"]) == str(identifier)
        )
        if match:
            selected.append((instant(row["occurred_at"]), row))
    selected.sort(key=lambda pair: (pair[0], str(pair[1]["change_id"])))
    if len({when for when, _ in selected}) != len(selected):
        fail("COLLECTION_PERIOD_CONFLICT", "同一设备在同一时刻有多项归属登记，请核对时间", 409)
    result = []
    for index, (start, row) in enumerate(selected):
        payload = row["payload"]
        if row["change_kind"] == "RETIRE":
            # 拆回 / 报废：盒子从这一刻起不在任何塘。前一段部署期因“下一事件封口”在此结束，
            # 本事件不生成新部署期；只有登记计划、从没换过塘的盒子，
            # 把计划在拆回前的那段写成一段封口部署期（起点 = 计划生效起点）。
            plan = payload.get("closed_plan")
            if plan:
                result.append(
                    {
                        "station_id": plan["station_id"],
                        "unit_id": plan["unit_id"],
                        "valid_from": instant(plan["valid_from"]),
                        "valid_until": start,
                        "basis_change_id": row["change_id"],
                    }
                )
            continue
        if row["change_kind"] == "REMOVE":
            # 取下探头：前一段安装在此结束，本事件不生成新的一段。只有登记计划、从没登记过安装的探头，
            # 把计划在取下前的那段写成一段封口安装期，否则计划会一直生效。
            plan = payload.get("closed_plan")
            if plan:
                result.append(
                    {
                        **plan,
                        "valid_from": instant(plan["valid_from"]),
                        "valid_until": start,
                        "basis_change_id": row["change_id"],
                        "resolution_state": "RESOLVED",
                        "discrepancy_codes": [],
                        "related_change_ids": [],
                    }
                )
            continue
        value = payload["deployment"] if kind == "GATEWAY" else payload["installation"]
        extra = {}
        if kind == "SENSOR":
            source = payload.get("source_installation", {})
            declared = source if source.get("assignment_basis") in {"REGISTERED_PLAN", "LEGACY_CONFIRMED"} and source.get("target_id") else None
            previous = result[-1] if result else initial or declared
            if index and selected[index - 1][1]["change_kind"] == "REMOVE":
                previous = None  # 已经取下，不再接在任何盒子上
            if previous and not result and instant(previous["valid_from"]) > start:
                previous = None
            conflict = row["change_kind"] == "TRANSFER" and (
                previous is None
                or previous.get("resolution_state") != "RESOLVED"
                or str(previous["gateway_id"]) != str(payload.get("source_gateway_id"))
                or previous["technical_asset_id"] != source.get("technical_asset_id")
            )
            related = []
            if conflict:
                related = list(
                    dict.fromkeys(
                        [
                            *(str(value) for value in (previous or {}).get("related_change_ids", [])),
                            *([str(previous["basis_change_id"])] if previous and previous.get("basis_change_id") else []),
                            str(row["change_id"]),
                        ]
                    )
                )
            extra = {
                "resolution_state": "UNPROVEN" if conflict else "RESOLVED",
                "discrepancy_codes": ["COLLECTION_SOURCE_TIMELINE_CONFLICT"] if conflict else [],
                "related_change_ids": related,
            }
        result.append(
            {
                **value,
                **extra,
                "valid_from": start,
                "valid_until": selected[index + 1][0] if index + 1 < len(selected) else None,
                "basis_change_id": row["change_id"],
            }
        )
    return result


def at(rows, when):
    point = instant(when)
    found = [
        row
        for row in rows
        if instant(row["valid_from"]) <= point
        and (row["valid_until"] is None or point < instant(row["valid_until"]))
    ]
    if len(found) > 1:
        fail("COLLECTION_PERIOD_CONFLICT", "有效归属区间重叠", 409)
    return found[0] if found else None


def overlapping(left, right):
    return (right["valid_until"] is None or instant(left["valid_from"]) < instant(right["valid_until"])) and (
        left["valid_until"] is None or instant(right["valid_from"]) < instant(left["valid_until"])
    )


def assert_addresses(installations, existing=()):
    """仅核已确认安装，不给现场探头改地址。"""
    for index, left in enumerate(installations):
        for right in [*installations[index + 1 :], *existing]:
            if str(left["physical_asset_id"]) == str(right["physical_asset_id"]):
                continue
            if (left["gateway_id"], left["bus_id"], left["modbus_address"]) == (
                right["gateway_id"],
                right["bus_id"],
                right["modbus_address"],
            ) and overlapping(left, right):
                fail("COLLECTION_ADDRESS_CONFLICT", "该盒子总线地址在此期间已有其它探头", 409)


def channel_semantic(config, device, channel):
    """与采集配置绑定语义一致；采样间隔/启停不会改变既有测量含义。"""
    output = next(o for o in device["template"]["outputs"] if o["channel_key"] == channel["channel_key"])
    bus = next(b for b in config["buses"] if b["bus_id"] == device["bus_id"])
    return {
        "asset_id": device["asset_id"],
        "point_id": device["point_id"],
        "bus": bus,
        "address": device["modbus_address"],
        "template_id": device["template"]["template_id"],
        "template_version": device["template"]["version"],
        "output": output,
        "blocks": sorted(device["template"].get("blocks", []), key=lambda b: b["block_id"]),
    }
