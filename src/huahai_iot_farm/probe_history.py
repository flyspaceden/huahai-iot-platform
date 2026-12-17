"""同一只探头换过盒子，历史仍是一条：来源目录合成一条，曲线把几段接起来。

换盒后通道、测点都是新编号，数据库按编号分来源；这里按“同一只实物、同一路输出、同一指标和单位”接上。
每一段都用原来的读数函数按塘去读，归塘和权限仍由数据库判断，别的塘那段读不出来。
"""

from datetime import datetime

import psycopg

from . import history_projection

DAY_MS = 24 * 3600 * 1000  # 没装历史索引时，直接查目录最多查一天（同大屏）
IDENTITY = ("gateway_id", "channel_id", "point_id", "asset_id")

# 没换过盒子的探头没有安装时段；换过的，第一段时段之前在登记时的那台盒子上。
_SEGMENTS = """WITH asked AS MATERIALIZED (
 SELECT DISTINCT physical_asset_id,channel_key,metric_code,coalesce(unit,'') AS unit
 FROM farm.sensor_channel_instances
 WHERE organization_id=farm.company() AND gateway_id=%s::uuid AND channel_id=%s
  AND (%s::text IS NULL OR physical_asset_id::text=%s) AND (%s::integer IS NULL OR metric_code=%s)
  AND (%s::text IS NULL OR coalesce(unit,'')=%s)
), only_one AS (
 SELECT * FROM asked WHERE (SELECT count(*) FROM asked)=1
), periods AS MATERIALIZED (
 SELECT p.gateway_id,p.technical_asset_id,p.valid_from,p.valid_until FROM only_one
 JOIN farm.sensor_installation_periods p USING(physical_asset_id)
 JOIN farm.collection_resources r
  ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
)
SELECT DISTINCT i.gateway_id::text AS gateway_id,i.channel_id,i.point_id,i.technical_asset_id AS asset_id
FROM only_one o JOIN farm.sensor_channel_instances i
 ON i.physical_asset_id=o.physical_asset_id AND i.channel_key=o.channel_key AND i.metric_code=o.metric_code
 AND coalesce(i.unit,'')=o.unit
WHERE i.organization_id=farm.company() AND (
 EXISTS(SELECT 1 FROM periods p WHERE p.gateway_id=i.gateway_id AND p.technical_asset_id=i.technical_asset_id
  AND p.valid_from<to_timestamp(%s/1000.0)
  AND (p.valid_until IS NULL OR p.valid_until>to_timestamp(%s/1000.0)))
 OR NOT EXISTS(SELECT 1 FROM periods p WHERE p.valid_from<=to_timestamp(%s/1000.0)))
ORDER BY 1,2,3,4"""


def _instant(value) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))


def _outputs(tx, rows) -> dict:
    """{(实物, 盒子, 通道): 探头的哪一路输出}。只有公司成员读得到，大屏幕账号和保险公司读不到。"""
    found = tx.all(
        "SELECT DISTINCT physical_asset_id::text AS physical,gateway_id::text AS gateway,channel_id,channel_key "
        "FROM farm.sensor_channel_instances WHERE organization_id=farm.company() "
        "AND physical_asset_id=ANY(%s::uuid[])",
        (sorted({str(row["physical_asset_id"]) for row in rows}),),
    )
    return {(row["physical"], row["gateway"], row["channel_id"]): row["channel_key"] for row in found}


def _side_by_side(rows) -> bool:
    """同一台盒子上同时在读的两路（一只探头两个深度的温度）不是先后两段，不能接成一条。"""
    ordered = sorted(rows, key=lambda row: (str(row["gateway_id"]), _instant(row["first_observed_at"])))
    return any(
        str(a["gateway_id"]) == str(b["gateway_id"])
        and _instant(b["first_observed_at"]) <= _instant(a["last_observed_at"])
        for a, b in zip(ordered, ordered[1:], strict=False)
    )


def _probes(tx, rows) -> list[list[dict]]:
    """目录里属于同一只探头同一路输出的排在一组；接不上的各自一组。"""
    groups: dict = {}
    for row in rows:
        physical = row.get("physical_asset_id")
        key = (str(physical), row.get("metric_code"), row.get("unit") or "") if physical else id(row)
        groups.setdefault(key, []).append(row)
    shared = [row for group in groups.values() if len(group) > 1 for row in group]
    if not shared:
        return [[row] for row in rows]
    outputs = _outputs(tx, shared)
    result = []
    for group in groups.values():
        parts: dict = {}
        for row in group:
            output = (
                outputs.get((str(row["physical_asset_id"]), str(row["gateway_id"]), row["channel_id"]))
                if len(group) > 1
                else None
            )
            parts.setdefault(output, []).append(row)
        for part in parts.values():
            result.extend([[row] for row in part] if _side_by_side(part) else [part])
    return result


def merge_catalog(tx, rows):
    """历史来源目录：同一只探头只留一条，编号用最近有读数的那一段。"""
    if not isinstance(rows, list):
        return rows
    result = []
    for group in _probes(tx, rows):
        if len(group) == 1:
            result += group
            continue
        latest = max(group, key=lambda row: _instant(row["last_observed_at"]))
        first = min(group, key=lambda row: _instant(row["first_observed_at"]))
        result.append(
            {
                **latest,
                "first_observed_at": first["first_observed_at"],
                "source_types": sorted({kind for row in group for kind in row.get("source_types") or []}),
            }
        )
    return result


def _segments(tx, unit_id, since_ms, until_ms, asked) -> list[dict]:
    """这只探头在这段时间接过的各台盒子上的编号，不含 asked 自己。"""
    gateway, channel = asked.get("gateway_id"), asked.get("channel_id")
    if not gateway or not channel:
        return []
    physical, metric, unit = asked.get("physical_asset_id"), asked.get("metric_code"), asked.get("unit")
    physical = None if physical is None else str(physical)
    if tx.one("SELECT farm.pond_map_member() AS member")["member"]:
        found = tx.all(
            _SEGMENTS,
            (gateway, channel, physical, physical, metric, metric, unit, unit, until_ms, since_ms, since_ms),
        )
    else:  # 大屏幕账号、保险公司读不到登记，从本塘的历史目录里认
        catalog = history_projection.read_catalog(tx, unit_id, since_ms, until_ms)
        rows = catalog["items"]
        # 只有没装索引才直接查原始读数；索引在重算就先只画所查那台盒子的，大基地直接查要几十秒
        if catalog.get("reason_code") == "HISTORY_INDEX_NOT_INSTALLED" and until_ms - since_ms <= DAY_MS:
            rows = tx.one(
                "SELECT farm.screen_pond_history_channels(%s,%s,%s) AS items", (unit_id, since_ms, until_ms)
            )["items"]
        found = next(
            (
                group
                for group in _probes(tx, rows)
                if any(
                    str(row["gateway_id"]) == str(gateway)
                    and row["channel_id"] == channel
                    and (metric is None or row["metric_code"] == metric)
                    and (physical is None or str(row["physical_asset_id"]) == physical)
                    for row in group
                )
            ),
            [],
        )
    return [
        {key: row[key] for key in IDENTITY}
        for row in found
        if (str(row["gateway_id"]), row["channel_id"]) != (str(gateway), channel)
    ]


def _joined(parts, since_ms, until_ms, buckets, asked) -> list[dict]:
    """几段合成一条：每个时间段仍只留最后一条读数，编号写成所查的那一条，真正的盒子另写。"""
    own = {key: str(asked[key]) for key in IDENTITY if asked.get(key) is not None}
    chosen: dict[int, tuple] = {}
    for rows in parts:
        for row in rows:
            at = round(_instant(row["observed_at"]).timestamp() * 1000)
            order = (at, str(row.get("telemetry_id")))
            bucket = (at - since_ms) * buckets // (until_ms - since_ms)
            if bucket not in chosen or order > chosen[bucket][0]:
                chosen[bucket] = (order, row)
    result = []
    for _, row in sorted(chosen.values(), key=lambda pair: pair[0]):
        if (
            str(row.get("gateway_id")) != str(asked["gateway_id"])
            or row.get("channel_id") != asked["channel_id"]
        ):
            row = {**row, **own, "recorded_gateway_id": row.get("gateway_id")}
        result.append(row)
    return result


def read(tx, unit_id, since_ms, until_ms, buckets, asked, one, allow=lambda segment: True):
    """按 asked 读一条曲线。one(编号) 用原来的函数读一段，返回读数列表，或历史索引的 {state, items}。"""
    own = one(asked)
    if own is None or isinstance(own, dict) and own["state"] != "READY":
        return own
    others = [s for s in _segments(tx, unit_id, since_ms, until_ms, asked) if allow(s)]
    if not others:
        return own
    parts = [own]
    for segment in others:
        part = one({**asked, **segment})
        if part is None or isinstance(part, dict) and part["state"] != "READY":
            return part
        parts.append(part)
    rows = [part["items"] if isinstance(part, dict) else part for part in parts]
    joined = _joined(rows, since_ms, until_ms, buckets, asked)
    return {**own, "items": joined} if isinstance(own, dict) else joined


def unit_rows(tx, unit_id, metric, since_ms, until_ms, gateway, channel, buckets):
    """某一路探头的分段读数，走 farm.koi_unit_telemetry（按这一路的索引取数）。"""

    def one(source):
        return (
            tx.one(
                "SELECT farm.koi_unit_telemetry(%s,%s,%s,%s,%s,%s,%s) AS rows",
                (
                    unit_id,
                    metric,
                    since_ms,
                    until_ms,
                    str(source["gateway_id"]),
                    source["channel_id"],
                    buckets,
                ),
            )["rows"]
            or []
        )

    asked = {"gateway_id": str(gateway), "channel_id": channel, "metric_code": metric}
    return read(tx, unit_id, since_ms, until_ms, buckets, asked, one)


def only_probe_rows(tx, unit_id, metric, since_ms, until_ms, buckets):
    """没指定是哪只探头时：这段时间这项指标只有一只探头就读它，有几只就不猜，返回空。"""
    rows = tx.one(
        "SELECT farm.screen_pond_history_channels(%s,%s,%s) AS items", (unit_id, since_ms, until_ms)
    )["items"]
    found = [row for row in merge_catalog(tx, rows) if row["metric_code"] == metric]
    if len(found) != 1:
        return []
    return unit_rows(
        tx, unit_id, metric, since_ms, until_ms, found[0]["gateway_id"], found[0]["channel_id"], buckets
    )


def is_identity_conflict(error) -> bool:
    return (
        isinstance(error, psycopg.errors.RaiseException)
        and error.diag.message_primary == "HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED"
    )
