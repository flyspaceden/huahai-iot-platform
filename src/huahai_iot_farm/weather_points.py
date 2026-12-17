"""加了气象探头，自动算作基地气象（设计稿 8.3，迁移 140）。

存新设置时，数据库触发器把新加的气象探头记成 PENDING；预警评价任务每轮调 apply_all：来了第一条读数就把测点
加进 farm.alert_weather_sources，探头取下或换走（probe_gone 记 ENDING）就去掉。只动系统自己加的测点，
人选的测点、预报来源和位置证明原样保留；没有变化就不写，免得来源版本一直往上加。
"""

from __future__ import annotations

import logging
from uuid import UUID

import psycopg
from pydantic import Field

from . import alert_weather
from . import models as m
from .repository import FarmError

LOGGER = logging.getLogger(__name__)
MAX_POINTS = 30  # 与 alert_weather.SourceSave、farm.station_weather_rows 的上限相同


class AutoSave(m.Input):
    expected_version: int
    observed_point_ids: list[UUID] = Field(max_length=MAX_POINTS)
    reason: str


def probe_gone(tx, gateway_id, physical_asset_id) -> None:
    """探头从这台盒子上取下或换走：只登记，来源由评价任务改，所以操作的人不需要气象来源的权限。"""
    tx.execute(
        """UPDATE farm.alert_weather_auto_points SET state='ENDING',reason='PROBE_GONE',updated_at=now()
        WHERE organization_id=%s AND gateway_id=%s AND state IN('PENDING','ADDED','FULL')
        AND asset_id IN(SELECT c.technical_asset_id FROM farm.sensor_channel_instances c
                        WHERE c.organization_id=%s AND c.gateway_id=%s AND c.physical_asset_id=%s)""",
        (tx.org, gateway_id, tx.org, gateway_id, physical_asset_id),
    )


def apply_all(tx) -> None:
    """本公司每个有待办的基地处理一遍。每个基地一个保存点，出错只跳过这个基地，下一轮再来。"""
    from .alert_engine import RETRY_ERRORS, SKIP_ERRORS

    for row in tx.all(
        """SELECT DISTINCT a.station_id FROM farm.alert_weather_auto_points a
        JOIN iot.stations s USING(organization_id,station_id)
        WHERE a.organization_id=%s AND s.status='ACTIVE' AND a.state IN('PENDING','ADDED','FULL','ENDING')
        ORDER BY a.station_id""",
        (tx.org,),
    ):
        try:
            with tx.connection.transaction():
                apply(tx, row["station_id"])
        except Exception as error:  # 只吞单个基地可跳过的错误，其余原样抛出（同 alert_engine.evaluate）
            if isinstance(error, RETRY_ERRORS) and not isinstance(error, SKIP_ERRORS):
                raise
            if not isinstance(error, (psycopg.Error, FarmError)):
                raise
            LOGGER.warning(
                "自动登记基地气象跳过一个基地 organization=%s station=%s",
                tx.org,
                row["station_id"],
                exc_info=True,
            )


def _mark(tx, row, state, reason=None) -> None:
    if (row["state"], row["reason"]) == (state, reason):
        return
    tx.execute(
        "UPDATE farm.alert_weather_auto_points SET state=%s,reason=%s,updated_at=now(),"
        "added_at=CASE WHEN %s='ADDED' THEN now() ELSE added_at END "
        "WHERE organization_id=%s AND gateway_id=%s AND asset_id=%s AND point_id=%s",
        (state, reason, state, tx.org, row["gateway_id"], row["asset_id"], row["point_id"]),
    )


def apply(tx, station_id) -> None:
    alert_weather.lock_source(tx, station_id)
    rows = tx.all(
        """SELECT * FROM farm.alert_weather_auto_points WHERE organization_id=%s AND station_id=%s
        AND state IN('PENDING','ADDED','FULL','ENDING') ORDER BY created_at,point_id""",
        (tx.org, station_id),
    )
    if not rows:
        return
    source = alert_weather._source(tx, station_id)
    before = list(source["observed_point_ids"]) if source else []
    points, ours = list(before), set()
    for row in rows:
        if row["state"] != "ADDED":
            continue
        if row["point_id"] in before:
            ours.add(row["point_id"])
        else:
            _mark(tx, row, "DISMISSED", "REMOVED_BY_PERSON")
    for row in rows:
        if row["state"] != "ENDING":
            continue
        # 同一个测点换了一只探头在用：测点留着
        if row["added_at"] and row["point_id"] in points and row["point_id"] not in ours:
            points.remove(row["point_id"])
        _mark(tx, row, "ENDED", "PROBE_GONE")
    waiting = [row for row in rows if row["state"] in {"PENDING", "FULL"}]
    # 查可选测点要翻最近读数，来源满着又没有新探头时不查
    if any(row["state"] == "PENDING" for row in waiting) or (waiting and len(points) < MAX_POINTS):
        options = tx.one("SELECT farm.environment_source_point_options(%s) AS items", (station_id,))["items"]
        ready = {str(item["point_id"]) for item in options}
        for row in waiting:
            if str(row["point_id"]) not in ready:
                continue
            if row["point_id"] in points:
                if row["point_id"] in ours:
                    _mark(tx, row, "ADDED")
                else:  # 人已经选了这个测点：以后归人管，取下探头时也不动
                    _mark(tx, row, "DISMISSED", "ALREADY_SELECTED")
            elif len(points) >= MAX_POINTS:
                _mark(tx, row, "FULL", "SOURCE_FULL")
            else:
                points.append(row["point_id"])
                ours.add(row["point_id"])
                _mark(tx, row, "ADDED")
    if points == before:
        return
    station = alert_weather.configuration_target(tx, station_id)
    added = set(points) - set(before)
    body = AutoSave(
        expected_version=source["version"] if source else 0,
        observed_point_ids=points,
        reason="加了气象探头，自动算作基地气象" if added else "气象探头已取下或换走，自动去掉",
    )
    # 位置证明和当时的基地位置要成对留着：只换位置会让旧证明冒充新位置的证明
    alert_weather.write_source(
        tx,
        station_id,
        source,
        body,
        provider=source["provider"] if source else None,
        proof=source["location_proof"] if source else {},
        snapshot=source["station_snapshot"] if source else alert_weather._position(station),
    )
