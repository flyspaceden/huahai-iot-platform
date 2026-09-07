"""Persisted scenario-only capability snapshots, never production protocol metrics."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime

from .metrics import require_metric

STATIONS = ("yangjiang_station_01", "huizhou_station_01", "maoming_station_01")
# (label, cadence, (name, label, unit, baseline, protocol code or None))
CATEGORIES = {
    "soil": (
        "土壤",
        1800,
        (
            ("temperature", "土壤温度", "℃", 25, 41301),
            ("moisture", "土壤湿度", "%VWC", 58, 41302),
            ("ec", "土壤电导率", "mS/cm", 1.2, 41303),
            ("ph", "土壤pH", "", 6.8, 41304),
        ),
    ),
    "water": (
        "水体",
        300,
        (
            ("temperature", "水温", "℃", 24, 41201),
            ("ph", "水体pH", "", 7.4, 41202),
            ("oxygen", "溶解氧", "mg/L", 6.8, 41206),
            ("ammonia", "氨氮", "mg/L", 0.18, 41207),
            ("turbidity", "浊度", "NTU", 8, 41203),
        ),
    ),
    "feed": (
        "饲料",
        900,
        (
            ("level", "饲料料位", "%", 65, None),
            ("weight", "饲料存量", "kg", 180, None),
            ("moisture", "饲料水分", "%", 12, None),
        ),
    ),
    "air": (
        "空气",
        300,
        (
            ("temperature", "空气温度", "℃", 26, 41101),
            ("humidity", "相对湿度", "%", 65, 41102),
            ("co2", "二氧化碳", "ppm", 450, 41107),
            ("ammonia", "空气氨气", "ppm", 3, 41108),
        ),
    ),
    "climate": (
        "气候",
        300,
        (
            ("wind", "风速", "m/s", 2.5, None),
            ("rain", "小时降雨量", "mm", 0.8, None),
            ("pressure", "气压", "hPa", 1010, None),
            ("light", "光照强度", "lux", 20000, 41105),
        ),
    ),
    "sonar": (
        "声纳",
        300,
        (
            ("density", "目标密度", "尾/m³", 2.8, None),
            ("count", "识别目标数量", "尾", 36, None),
            ("speed", "目标游速", "m/s", 0.4, None),
        ),
    ),
    "image": (
        "图像",
        1800,
        (
            ("coverage", "图像目标覆盖率", "%", 72, None),
            ("activity", "活动指数", "", 0.7, None),
            ("anomaly", "示例异常区域占比", "%", 1.5, None),
        ),
    ),
    "remote": (
        "遥感",
        21600,
        (
            ("coverage", "地表植被覆盖率", "%", 78, None),
            ("ndvi", "植被指数", "", 0.72, None),
            ("temperature", "地表温度", "℃", 28, None),
        ),
    ),
}


def build_snapshots(station_code: str, now: int, protocol_codes: set[int]) -> list[dict]:
    if station_code not in STATIONS:
        return []
    if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
        raise ValueError("now must be positive integer timestamp")
    records = []
    for category, (label, interval, definitions) in CATEGORIES.items():
        bucket = (now + 28800) // interval * interval - 28800
        seed = int.from_bytes(hashlib.sha256(f"{station_code}:{category}".encode()).digest()[:4])
        fields = []
        for index, (name, field_label, unit, baseline, code) in enumerate(definitions):
            if code in protocol_codes:
                metric = require_metric(code)
                fields.append(
                    dict(
                        key=f"protocol.{code}",
                        protocol_code=code,
                        label=metric.name,
                        unit=metric.unit,
                        value=None,
                    )
                )
            else:
                value = round(baseline * (1 + 0.08 * math.sin(bucket / interval / 5 + seed + index)), 3)
                if name == "count":
                    value = round(value)
                fields.append(dict(key=f"demo.{category}.{name}", label=field_label, unit=unit, value=value))
        record = dict(
            category=category,
            label=label,
            observed_at=datetime.fromtimestamp(bucket, UTC).isoformat(),
            interval_seconds=interval,
            source_type="TEST_GENERATOR",
            data_truth="TEST_ONLY",
            scenario_only=True,
            fields=fields,
            summary="联调示例，非现场影像/检测结论；不用于生产控制。",
        )
        if category in {"image", "remote", "sonar"}:
            record["preview"] = dict(
                kind={"image": "image_grid", "remote": "remote_grid", "sonar": "sonar_points"}[category],
                values=[round((1 + math.sin(seed + bucket / interval / 5 + i)) / 2, 3) for i in range(36)],
            )
        records.append(record)
    return records


def refresh_snapshots(connection_factory, now: int) -> int:
    connection = connection_factory()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT station_id, station_code FROM iot.stations WHERE station_code = ANY(%s) "
                "AND source_type='TEST_GENERATOR' AND data_truth='TEST_ONLY' "
                "AND NOT field_telemetry_verified",
                (list(STATIONS),),
            )
            stations = list(cursor.fetchall())
            count = 0
            for station_id, station_code in stations:
                cursor.execute(
                    "SELECT DISTINCT s.metric_code FROM iot.sensors s JOIN iot.gateways g USING(gateway_id) "
                    "WHERE g.station_id=%s AND s.status='ACTIVE' AND g.auth_status='ACTIVE'",
                    (station_id,),
                )
                codes = {int(row[0]) for row in cursor.fetchall()}
                for snapshot in build_snapshots(station_code, now, codes):
                    cursor.execute(
                        """INSERT INTO iot.demo_capability_snapshots(station_id,category,observed_at,payload)
                        VALUES(%s,%s,%s,%s::jsonb) ON CONFLICT(station_id,category) DO UPDATE
                        SET observed_at=excluded.observed_at,payload=excluded.payload
                        WHERE demo_capability_snapshots.observed_at < excluded.observed_at""",
                        (
                            station_id,
                            snapshot["category"],
                            snapshot["observed_at"],
                            json.dumps(snapshot, ensure_ascii=False),
                        ),
                    )
                    count += 1
        connection.commit()
        return count
    except Exception as exc:
        connection.rollback()
        if getattr(exc, "sqlstate", None) == "42P01":
            return 0  # Migration not yet installed; existing telemetry stays operational.
        raise
    finally:
        connection.close()
