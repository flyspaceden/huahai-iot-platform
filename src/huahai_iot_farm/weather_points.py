"""加了气象探头，自动算作基地气象（设计稿 8.3，迁移 140）。

存新设置时，数据库触发器把新加的气象探头记成 PENDING；预警评价任务每轮调 apply_all：来了第一条读数就把测点
加进 farm.alert_weather_sources。探头取下、换走（probe_gone）或从设置里删掉（触发器）记 ENDING，它的测点再也
不会有读数，不管是人选的还是自动加的都去掉。盒子装回、换盒撤销（probes_back）时把平台去掉的加回来。
人去掉的（DISMISSED）不再加，换到别的盒子也不加。探头还在的，人选的测点、预报来源和位置证明原样保留；
没有变化就不写，免得来源版本一直往上加。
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


# 登记行 a 的测点在不在基地的气象来源里
IN_SOURCE = """EXISTS(SELECT 1 FROM farm.alert_weather_sources s WHERE s.organization_id={a}.organization_id
    AND s.station_id={a}.station_id AND {a}.point_id=ANY(s.observed_point_ids))"""
# 同一只探头接在别的盒子上时，是不是被人去掉了：看最近的一行。人刚去掉、评价任务还没记下来的也算
TAKEN_OUT = f"""coalesce((SELECT o.state='DISMISSED' OR (o.state='ADDED' AND NOT {IN_SOURCE.format(a="o")})
    FROM farm.sensor_channel_instances mine JOIN farm.sensor_channel_instances c
      ON c.organization_id=mine.organization_id AND c.physical_asset_id=mine.physical_asset_id
    JOIN farm.alert_weather_auto_points o
      ON o.organization_id=c.organization_id AND o.gateway_id=c.gateway_id AND o.asset_id=c.technical_asset_id
    WHERE mine.organization_id=a.organization_id AND mine.gateway_id=a.gateway_id
      AND mine.technical_asset_id=a.asset_id AND o.station_id=a.station_id
      AND (o.gateway_id,o.asset_id)<>(a.gateway_id,a.asset_id) {{newer}}
    ORDER BY o.updated_at DESC LIMIT 1),false)"""


def probes_back(tx, gateway_id, asset_ids) -> None:
    """盒子装回原来的基地，或换盒撤销后探头回到这台：平台自己去掉的加回来。还在来源里的直接算已加上，
    其余等有读数。人去掉的不动；换走以后在那台盒子上被人去掉的也不加。"""
    tx.execute(
        f"""UPDATE farm.alert_weather_auto_points a SET updated_at=now(),
        (state,reason)=(SELECT CASE WHEN x.out THEN 'DISMISSED' WHEN {IN_SOURCE.format(a="a")} THEN 'ADDED'
            ELSE 'PENDING' END,CASE WHEN x.out THEN 'REMOVED_BY_PERSON' END
          FROM (SELECT {TAKEN_OUT.format(newer="AND o.updated_at>=a.updated_at")} AS out) x)
        WHERE a.organization_id=%s AND a.gateway_id=%s AND a.asset_id=ANY(%s::text[])
        AND (a.state='ENDING' OR (a.state='ENDED' AND a.reason='PROBE_GONE'))""",
        (tx.org, gateway_id, list(asset_ids)),
    )


def probe_gone(tx, gateway_id, physical_asset_id) -> None:
    """探头从这台盒子上取下或换走：只登记，来源由评价任务改，所以操作的人不需要气象来源的权限。"""
    assets = """SELECT c.technical_asset_id FROM farm.sensor_channel_instances c
        WHERE c.organization_id=%s AND c.gateway_id=%s AND c.physical_asset_id=%s"""
    probe = (tx.org, gateway_id, physical_asset_id)
    # 已加过、现在却不在来源里：人刚去掉，评价任务还没来得及记。先记下，装回来才不会又加上
    tx.execute(
        f"""UPDATE farm.alert_weather_auto_points a SET state='DISMISSED',reason='REMOVED_BY_PERSON',
        updated_at=now() WHERE organization_id=%s AND gateway_id=%s AND state='ADDED'
        AND asset_id IN({assets}) AND NOT {IN_SOURCE.format(a="a")}""",
        (tx.org, gateway_id, *probe),
    )
    tx.execute(
        f"""UPDATE farm.alert_weather_auto_points SET state='ENDING',reason='PROBE_GONE',updated_at=now()
        WHERE organization_id=%s AND gateway_id=%s AND state IN('PENDING','ADDED','FULL')
        AND asset_id IN({assets})""",
        (tx.org, gateway_id, *probe),
    )
    # 人选的测点没有登记行，补一行让评价任务去掉
    tx.execute(
        """INSERT INTO farm.alert_weather_auto_points
        (organization_id,station_id,point_id,gateway_id,asset_id,state,reason)
        SELECT DISTINCT s.organization_id,s.station_id,p.point_id,c.gateway_id,c.technical_asset_id,
          'ENDING','PROBE_GONE'
        FROM farm.alert_weather_sources s CROSS JOIN LATERAL unnest(s.observed_point_ids) p(point_id)
        JOIN farm.sensor_channel_instances c ON c.point_id=p.point_id::text
        WHERE c.organization_id=%s AND c.gateway_id=%s AND c.physical_asset_id=%s
        AND s.organization_id=c.organization_id
        ON CONFLICT(gateway_id,asset_id,point_id,station_id)
        DO UPDATE SET state='ENDING',reason='PROBE_GONE',updated_at=now()""",
        probe,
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
                "自动登记基地气象跳过一个基地 organization=%s station=%s：%s %s",
                tx.org,
                row["station_id"],
                type(error).__name__,
                " ".join(str(error).split()),
            )


def _mark(tx, row, state, reason=None) -> None:
    if (row["state"], row["reason"]) == (state, reason):
        return
    tx.execute(
        "UPDATE farm.alert_weather_auto_points SET state=%s,reason=%s,updated_at=now() "
        "WHERE organization_id=%s AND station_id=%s AND gateway_id=%s AND asset_id=%s AND point_id=%s",
        (state, reason, tx.org, *(row[key] for key in ("station_id", "gateway_id", "asset_id", "point_id"))),
    )


def _ready(tx, station_id) -> set[str]:
    """此刻可选的测点：盒子在用当前设置，7 天内有读数。"""
    items = tx.one("SELECT farm.environment_source_point_options(%s) AS items", (station_id,))["items"]
    return {str(item["point_id"]) for item in items}


def apply(tx, station_id) -> None:
    alert_weather.lock_source(tx, station_id)
    rows = tx.all(
        f"""SELECT a.*,a.state='PENDING' AND a.created_at=a.updated_at
          AND {TAKEN_OUT.format(newer="")} AS taken_out
        FROM farm.alert_weather_auto_points a WHERE a.organization_id=%s AND a.station_id=%s
        AND a.state IN('PENDING','ADDED','FULL','ENDING') ORDER BY a.created_at,a.point_id""",
        (tx.org, station_id),
    )
    if not rows:
        return
    source = alert_weather._source(tx, station_id)
    before = list(source["observed_point_ids"]) if source else []
    points = list(before)
    for row in rows:
        if row["state"] != "ENDING":
            continue
        if row["point_id"] in points and not tx.one(
            "SELECT farm.weather_point_in_use(%s,%s,%s) AS used",
            (row["point_id"], row["gateway_id"], row["asset_id"]),
        )["used"]:
            points.remove(row["point_id"])
        _mark(tx, row, "ENDED", "PROBE_GONE")
    missing = [row for row in rows if row["state"] == "ADDED" and row["point_id"] not in before]
    for row in rows:
        if row["taken_out"]:  # 换盒后新登记的一行：人在原来那台盒子上去掉过
            _mark(tx, row, "DISMISSED", "REMOVED_BY_PERSON")
    waiting = [row for row in rows if row["state"] in {"PENDING", "FULL"} and not row["taken_out"]]
    # 查可选测点要翻最近读数，来源满着又没有新探头时不查
    if (
        missing
        or any(row["state"] == "PENDING" for row in waiting)
        or (waiting and len(points) < MAX_POINTS)
    ):
        ready = _ready(tx, station_id)
        for row in missing:
            if str(row["point_id"]) in ready:
                _mark(tx, row, "DISMISSED", "REMOVED_BY_PERSON")
            else:  # 页面只能带上可选的测点，不可选的保存时会自己掉出去，不是人去掉的：等有读数再加
                _mark(tx, row, "PENDING")
        for row in waiting:
            if row["point_id"] in points:
                _mark(tx, row, "ADDED")
            elif str(row["point_id"]) not in ready:
                continue
            elif len(points) >= MAX_POINTS:
                _mark(tx, row, "FULL", "SOURCE_FULL")
            else:
                points.append(row["point_id"])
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
