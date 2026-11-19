"""设备系统重做：一张设备清单（盒子+探头）、系统算出的数据状态、报修工单。

建在已上线的采集设备数据之上（盒子所在塘、探头所在盒子），不另建并行台账。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from . import collection_repository as collection_repo
from . import collection_service as collection
from .repository import FarmError, fail

DELAYED_AFTER = timedelta(minutes=30)
OFFLINE_AFTER = timedelta(hours=6)
STATUS_ORDER = {"OFFLINE": 0, "NO_DATA": 1, "DELAYED": 2, "NOT_INSTALLED": 3, "NORMAL": 4}
STATUS_LABELS = {
    "NORMAL": "正常", "DELAYED": "数据延迟", "OFFLINE": "离线", "NO_DATA": "从未收到数据", "NOT_INSTALLED": "未安装",
}
RESOLUTION_LABELS = {"FIXED": "修好了", "REPLACED": "换了新设备", "RETIRED": "报废", "NO_FAULT": "检查没问题"}


def _data_status(installed, last, now):
    if not installed:
        return "NOT_INSTALLED"
    if last is None:
        return "NO_DATA"
    age = now - last
    return "NORMAL" if age <= DELAYED_AFTER else "DELAYED" if age <= OFFLINE_AFTER else "OFFLINE"


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def sensor_display_name(name, *, technical_id=None, model=None, address=None, physical_id=None):
    """探头显示名：用户起的名称 > 型号 + 地址 > 短编号。登记时没起名会存成技术编号/UUID，这种不直接给人看。"""
    text = (name or "").strip()
    if text and text != technical_id and not _UUID.search(text):
        return text
    parts = [model] if model else []
    if address is not None:
        parts.append(f"地址{address}")
    if parts:
        return " · ".join(parts if model else ["探头", *parts])
    return "探头 #" + str(physical_id or technical_id or "")[:6].replace("-", "")


def _sensor_name(tx, row, models):
    installation = row.get("current_installation") or {}
    technical = installation.get("technical_asset_id")
    name = (row.get("name") or "").strip()
    if name and name != technical and not _UUID.search(name):
        return name
    gateway = str(installation.get("gateway_id") or "")
    if gateway and gateway not in models:
        try:
            config = collection_repo.evidence(tx, gateway).get("config") or {}
        except FarmError:  # 配置读不到时退回地址/短编号，不让清单整体失败
            config = {}
        models[gateway] = {
            d.get("asset_id"): (d.get("template") or {}).get("model_name") for d in config.get("devices", [])
        }
    return sensor_display_name(
        name,
        technical_id=technical,
        model=models.get(gateway, {}).get(technical),
        address=installation.get("modbus_address"),
        physical_id=row.get("physical_asset_id"),
    )


def devices(tx, *, now=None):
    tx.require("collection.read")
    now = now or datetime.now(UTC)
    gateways = collection.equipment(tx, "GATEWAY")["items"]
    sensors = collection.equipment(tx, "SENSOR")["items"]
    ids = list({row["gateway_id"] for row in gateways + sensors})
    last = {
        str(r["gateway_id"]): r
        for r in (tx.all("SELECT * FROM farm.device_last_data(%s::uuid[])", (ids,)) if ids else [])
    }
    orders = {
        str(r["device_id"]): r["n"]
        for r in tx.all(
            """SELECT device_id,count(*) n FROM farm.device_work_orders
            WHERE organization_id=%s AND status<>'DONE' GROUP BY device_id""",
            (tx.org,),
        )
    }
    items = []
    models = {}
    for row in gateways + sensors:
        deployment = row.get("current_deployment") or {}
        installed = bool(deployment) if row["kind"] == "GATEWAY" else bool(row.get("current_installation") and deployment)
        seen = last.get(str(row["gateway_id"]), {})
        last_data = seen.get("last_observed_at") or seen.get("last_seen_at")
        status = _data_status(installed, last_data, now)
        items.append({
            "kind": row["kind"],
            "kind_label": "盒子" if row["kind"] == "GATEWAY" else "探头",
            "device_id": row["equipment_id"],
            "gateway_id": row["gateway_id"],
            "name": row["name"] if row["kind"] == "GATEWAY" else _sensor_name(tx, row, models),
            "unit_id": deployment.get("unit_id"),
            "unit_name": deployment.get("unit_name"),
            "station_id": deployment.get("station_id"),
            "installed": installed,
            "last_data_at": last_data,
            "data_status": status,
            "data_status_label": STATUS_LABELS[status],
            "needs_review": (row.get("discrepancy") or {}).get("state") == "NEEDS_REVIEW",
            "open_orders": orders.get(row["equipment_id"], 0),
            "can_move": row["kind"] == "GATEWAY" and "DEPLOY" in (row.get("allowed_actions") or []),
            # 换塘时原样带回，服务端据此拒绝基于过期信息的操作。
            "expected": row.get("expected"),
        })
    items.sort(key=lambda i: (
        STATUS_ORDER[i["data_status"]] if i["installed"] else 3, -i["open_orders"], i["kind"], i["name"] or "",
    ))
    summary = {key: sum(1 for i in items if i["data_status"] == key) for key in STATUS_LABELS}
    summary["open_orders"] = sum(i["open_orders"] for i in items)
    return {"items": items, "summary": summary, "status_labels": STATUS_LABELS}


def _order_view(row):
    return {
        **row,
        "status_label": {"OPEN": "待处理", "IN_PROGRESS": "维修中", "DONE": "已完成"}[row["status"]],
        "resolution_label": RESOLUTION_LABELS.get(row["resolution"]) if row.get("resolution") else None,
    }


def _device_unit(tx, kind, device_id):
    """报修时确认设备属于本公司且当前账号可见，并带出所在塘。"""
    row = collection.gateway_detail(tx, device_id) if kind == "GATEWAY" else collection.sensor_detail(tx, device_id)
    deployment = row.get("current_deployment") or {}
    return row, deployment.get("unit_id")


def list_orders(tx, *, status=None, device_id=None):
    tx.require("collection.read")
    clauses, params = ["organization_id=%s"], [tx.org]
    if status == "ACTIVE":
        clauses.append("status<>'DONE'")
    elif status:
        clauses.append("status=%s")
        params.append(status)
    if device_id:
        clauses.append("device_id=%s")
        params.append(device_id)
    rows = tx.all(
        "SELECT * FROM farm.device_work_orders WHERE " + " AND ".join(clauses)
        + " ORDER BY (status='DONE'),created_at DESC LIMIT 200",
        params,
    )
    return {"items": [_order_view(r) for r in rows]}


def create_order_row(tx, device_kind, device_id, title, detail):
    """建报修单（不含幂等包装），供报修接口与“预警处理时同时报修”共用。"""
    tx.require("collection.read")
    _device, unit_id = _device_unit(tx, device_kind, device_id)
    row = tx.insert("device_work_orders", {
        "organization_id": tx.org, "device_kind": device_kind, "device_id": device_id,
        "unit_id": unit_id, "title": title, "detail": detail,
        "created_by": tx.actor, "updated_by": tx.actor,
    })
    return _order_view(row)


def create_order(tx, body):
    return tx.command(
        "device-work-orders", body,
        lambda: create_order_row(tx, body.device_kind, body.device_id, body.title, body.detail),
    )


def update_order(tx, order_id, body):
    def apply():
        tx.require("collection.deploy")
        row = tx.one(
            "SELECT * FROM farm.device_work_orders WHERE organization_id=%s AND order_id=%s FOR UPDATE",
            (tx.org, order_id),
        )
        if not row:
            fail()
        if row["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "这张报修单刚被别人处理过，已为你刷新", 409)
        if row["status"] == "DONE":
            fail("VALIDATION_FAILED", "这张报修单已经完成", 409)
        if body.action == "START":
            if row["status"] != "OPEN":
                fail("VALIDATION_FAILED", "这张报修单已经在维修中", 409)
            changes = {"status": "IN_PROGRESS", "assignee_id": tx.actor}
        else:
            changes = {"status": "DONE", "resolution": body.resolution, "resolution_note": body.note,
                       "closed_at": datetime.now(UTC), "assignee_id": row["assignee_id"] or tx.actor}
        updated = tx.one(
            "UPDATE farm.device_work_orders SET " + ",".join(f"{k}=%s" for k in changes)
            + ",updated_by=%s,updated_at=clock_timestamp(),version=version+1"
            " WHERE organization_id=%s AND order_id=%s AND version=%s RETURNING *",
            (*changes.values(), tx.actor, tx.org, order_id, body.expected_version),
        )
        if not updated:
            fail("VERSION_CONFLICT", "这张报修单刚被别人处理过，已为你刷新", 409)
        return _order_view(updated)

    return tx.command(f"device-work-order:{order_id}", body, apply)
