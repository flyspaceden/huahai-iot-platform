"""只读大屏最后保存的联调预警，不调用会评估、初始化或写状态的旧GET。"""

import psycopg

from huahai_iot_farm.repository import PostgresFarmRepository, fail


def read_water_monitor(connect_factory, actor, organization_id, unit, params):
    station_id = unit["station_id"] if unit else params.get("station_id")
    unit_id = unit["unit_id"] if unit else None

    def get(tx):
        tx.require("iot.alerts.read")
        tx.resource("unit", unit_id) if unit_id else tx.resource("station", station_id)
        return tx.one("SELECT farm.water_monitor_saved(%s,%s) AS result", (unit_id, station_id))["result"]

    try:
        return PostgresFarmRepository(connect_factory).run(
            actor["user_id"],
            organization_id,
            get,
            iam_stations=actor.get("iam_stations"),
            admin_id=actor.get("admin_user_id"),
        )
    except psycopg.errors.RaiseException as exc:
        if "HUAI_REASON:RESOURCE_NOT_FOUND" in str(exc):
            fail()
        raise
