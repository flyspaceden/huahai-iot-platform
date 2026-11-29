"""Station-bound, read-only aeration predictions; no commands or execution facts."""

from datetime import datetime, time, timedelta
from math import isfinite
from statistics import median
from zoneinfo import ZoneInfo

YONGXING_STATION = "8a8f96a4-ca51-409a-8ac2-418db39b3785"
# 只认站点 + 测点 + 溶氧指标；网关/通道/资产随现场换盒子变化，取当前绑定行自身的值。
DO_POINT = "f53a4fe5-2b0d-47c9-b52f-09c98ea11b18"
ZONE = ZoneInfo("Asia/Shanghai")
VERSION = "yongxing-reference-v1"
REPORTED_EPOCH = 1
# 用户提供的本塘参数；阈值是预测模型假设，不是已批准控制值。
PROFILE = {
    "station_id": YONGXING_STATION, "name": "阳江永兴 · 18亩金鲳塘",
    "unit_count": 7, "assumed_input_kw": 1.5, "area_mu": 18, "depth_m": 2,
    "fish_count_reference": 40000, "average_weight_g": 180,
    "feeding_windows": ["08:00–10:00", "14:00–17:00"],
    "feed_kg_per_meal": [140, 150], "salinity_per_mille": [7, 8],
    "baseline_night": "19:00–次日08:30", "baseline_night_count": 7,
    "baseline_day_count": 1, "reference_target_mg_l": 5.5,
}


def _at(value):
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return at if at.tzinfo is not None else None
    except ValueError:
        return None


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _fresh(metric, now, code, low, high):
    at = _at(metric.get("observed_at"))
    return bool(
        metric.get("rule", {}).get("metric_code") == code
        and at and 0 <= (now - at).total_seconds() < 120
        and metric.get("quality") in ("GOOD", "SUSPECT")
        and metric.get("status") not in ("disabled", "quality", "stale", "waiting")
        and _number(metric.get("value")) and low < metric["value"] <= high
    )


def _trend(metric, now):
    """Only a continuous tail of distinct real samples may support a reduction."""
    points = {}
    for row in metric.get("history", [])[-120:]:
        at = _at(row.get("at"))
        if not at or not 0 <= (now - at).total_seconds() <= 1200:
            continue
        if (row.get("quality") not in ("GOOD", "SUSPECT")
                or not _number(row.get("value")) or not 0 < row["value"] <= 12):
            points.clear()
            continue
        if row.get("gap_before"):
            points.clear()
        points[at] = row["value"]
    ordered = sorted(points.items())
    tail = []
    for at, value in ordered:
        if tail and (at - tail[-1][0]).total_seconds() > 120:
            tail = []
        tail.append((at, value))
    if (len(tail) < 3 or (tail[-1][0] - tail[0][0]).total_seconds() < 120
            or tail[-1][0] != _at(metric.get("observed_at"))):
        return None
    # 首尾小组中位数降低单样本抖动，不把升氧趋势外推成未来安全余量。
    width = min(3, len(tail) // 3)
    first, last = tail[:width], tail[-width:]
    seconds = (sum(at.timestamp() for at, _ in last) / width
               - sum(at.timestamp() for at, _ in first) / width)
    return (median(v for _, v in last) - median(v for _, v in first)) * 3600 / seconds


def _baseline(at):
    clock = at.astimezone(ZONE).time()
    return 7 if clock >= time(19) or clock < time(8, 30) else 1


def _schedule(now, count_at, extra=()):
    end = now + timedelta(hours=24)
    cuts = {now, end, *(at for at in extra if now < at < end)}
    local = now.astimezone(ZONE)
    for offset in range(3):
        day = local.date() + timedelta(days=offset)
        for clock in (time(8, 30), time(19), time(22)):
            at = datetime.combine(day, clock, ZONE)
            if now < at < end:
                cuts.add(at)
    result = []
    ordered = sorted(cuts)
    for start, stop in zip(ordered, ordered[1:], strict=False):
        count = count_at(start + (stop - start) / 2)
        if result and result[-1]["count"] == count:
            result[-1]["end_at"] = stop.isoformat()
        else:
            result.append({"start_at": start.isoformat(), "end_at": stop.isoformat(), "count": count})
    return result


def _kwh(schedule):
    return sum(
        row["count"] * PROFILE["assumed_input_kw"]
        * (_at(row["end_at"]) - _at(row["start_at"])).total_seconds() / 3600
        for row in schedule
    )


def _point_of(row):
    """通道行（point_id）或指标行（rule.binding.point_id）的测点。"""
    if "point_id" in row:
        return row.get("point_id")
    return (row.get("rule") or {}).get("binding", {}).get("point_id")


def _code_of(row):
    if "metric_code" in row:
        return row.get("metric_code")
    return (row.get("rule") or {}).get("metric_code")


def reported_oxygen_channel(station_id, rows):
    """本站当前恰好一条“永兴测点 + 溶氧41206”的行才返回；零条或多条都不预测。"""
    if str(station_id) != YONGXING_STATION:
        return None
    # 网关号必须存在：否则水温按 gateway_id 跟随时会出现 None == None 的误配。
    matching = [row for row in rows if isinstance(row, dict) and row.get("gateway_id")
                and _point_of(row) == DO_POINT and _code_of(row) == 41206]
    return matching[0] if len(matching) == 1 else None


def build_aeration_advice(station_id, metrics, now):
    if str(station_id) != YONGXING_STATION:
        return None
    if now.tzinfo is None:
        raise ValueError("An aware forecast time is required")
    local = now.astimezone(ZONE)
    baseline = _schedule(now, _baseline)
    # 按固定测点认溶氧探头（恰好一条）；不以指标名称挑选另一口塘的同名探头。
    oxygen = reported_oxygen_channel(station_id, metrics) or {}
    valid = _fresh(oxygen, now, 41206, 0, 12)
    # 水温须与溶氧同一测点、同一当前网关。
    temperature = next((m for m in metrics if oxygen and m.get("rule", {}).get("metric_code") == 41201
                        and m.get("gateway_id") == oxygen.get("gateway_id")
                        and m.get("rule", {}).get("binding", {}).get("point_id") == DO_POINT
                        and _fresh(m, now, 41201, 0, 45)), None)
    slope = _trend(oxygen, now) if valid else None
    projected = oxygen["value"] + min(slope or 0, 0) * 0.5 if valid else None
    flexible_end = datetime.combine(local.date(), time(22), ZONE)
    flexible = time(19) <= local.time() < time(22)
    reduction_count = 7
    reason = "按原安排预测，当前不减少台数"
    state = "BASELINE"
    if not valid:
        reason = "读数异常、过期或来源已变化，按原安排预测"
    elif projected < PROFILE["reference_target_mg_l"]:
        reason = "溶氧或未来30分钟趋势偏低，建议7台并复测"
        state = "INCREASE"
    elif flexible and slope is not None and temperature and temperature["value"] < 32:
        reduction_count = 5 if projected >= 6.5 else 6 if projected >= 6 else 7
        if reduction_count < 7:
            state = "REDUCE"
            reason = "晚间当前读数及短时趋势留有预测余量，分时减少台数"
    emergency_end = now + timedelta(minutes=30)

    def proposed(at):
        if state == "INCREASE" and at < emergency_end:
            return 7
        if state == "REDUCE" and now <= at < flexible_end:
            return reduction_count
        return _baseline(at)

    schedule = _schedule(now, proposed, (flexible_end, emergency_end))
    original, predicted = _kwh(baseline), _kwh(schedule)
    saved = original - predicted
    validity = min(now + timedelta(seconds=60), _at(oxygen["observed_at"]) + timedelta(seconds=120)) \
        if valid else now + timedelta(seconds=60)
    if state == "REDUCE":
        validity = min(validity, _at(temperature["observed_at"]) + timedelta(seconds=120))
    return {
        "station_id": YONGXING_STATION, "profile_version": VERSION, "profile": PROFILE,
        "mode": "PREDICTION_REFERENCE", "state": state, "control_enabled": False,
        "generated_at": now.isoformat(), "valid_until": validity.isoformat(),
        "horizon_end_at": (now + timedelta(hours=24)).isoformat(),
        "recommended_count": schedule[0]["count"], "switch_at": schedule[0]["end_at"],
        "review_at": min(now + timedelta(minutes=15), _at(schedule[0]["end_at"])).isoformat(),
        "reason": reason, "schedule": schedule, "baseline_schedule": baseline,
        "baseline_kwh": round(original, 3), "predicted_kwh": round(predicted, 3),
        "saved_kwh": round(saved, 3), "saved_percent": round(saved / original * 100, 2),
        "evidence": {
            "channel_id": oxygen.get("channel_id"), "gateway_id": oxygen.get("gateway_id"),
            "asset_id": oxygen.get("asset_id"),
            "do_mg_l": oxygen.get("value") if valid else None,
            "observed_at": oxygen.get("observed_at"), "quality": oxygen.get("quality", "MISSING"),
            "calibration_state": oxygen.get("calibration_state", "UNVERIFIED"),
            "trend_mg_l_h": round(slope, 3) if slope is not None else None,
            "projected_30min_mg_l": round(projected, 3) if projected is not None else None,
            "temperature_c": temperature["value"] if temperature else None,
            "temperature_observed_at": temperature["observed_at"] if temperature else None,
        },
        "assumptions": [
            "7台设备，每台整机输入假设为1.5千瓦；原安排19:00至次日08:30开7台，白天1台。",
            "按接下来24小时完整分段计算，仅改变当前建议时段；其余时段保持原安排。",
            "仅19:00–22:00比较5/6/7台；需连续独立样本、30分钟预测溶氧≥6.0/6.5及水温<32℃。",
            "5.5mg/L、6.0/6.5mg/L及32℃均为本版预测模型参数，不是现场已批准控制阈值。",
            "低氧建议增开按未来30分钟估算，之后回到原安排重新评价；节电量可以为负。",
            "台数变化对传氧与水流的影响尚未识别；预测不证明同等供氧、最优配置或已节电。",
            "探头质量与标定状态保留；建议不写入设备命令、不发送通知、不改变预警规则。",
        ],
    }


def predict_from_reported_channels(station, candidates, latest, reader, now):
    """Use current reported bindings independently of saved commissioning rules."""
    from .metadata_repository import MetadataRepositoryError
    from .screens_channels import channel_observation

    if str(station.station_id) != YONGXING_STATION:
        return None

    def convert(row, channel):
        identity = ("gateway_id", "channel_id", "asset_id", "point_id", "metric_code",
                    "config_revision", "binding_revision")
        if (not isinstance(row, dict) or row.get("source_type") != "DEVICE"
                or row.get("invalidated") or not _number(row.get("observed_at_ms"))
                or abs(row["observed_at_ms"] - now.timestamp() * 1000) > 7 * 86400000
                or type(row.get("config_epoch")) is not int
                or row.get("config_epoch") != channel.get("config_epoch", REPORTED_EPOCH)
                or any(row.get(k) != channel.get(k) or type(row.get(k)) is not type(channel.get(k))
                       for k in identity)):
            return None
        return channel_observation(row, channel, station)

    oxygen_channel = reported_oxygen_channel(station.station_id, candidates)
    if oxygen_channel is not None and oxygen_channel.get("unit") != "mg/L":
        oxygen_channel = None
    metrics = []
    try:
        for code, unit in ((41206, "mg/L"), (41201, "℃")):
            if oxygen_channel is None:
                break
            if code == 41206:
                channel = oxygen_channel
            else:
                # 水温跟随溶氧当前所在网关，换盒子后历史与预测都按当前绑定读取。
                channels = [c for c in candidates if c.get("metric_code") == code
                            and c.get("unit") == unit
                            and c.get("gateway_id") == oxygen_channel.get("gateway_id")
                            and c.get("point_id") == DO_POINT]
                if len(channels) != 1:
                    continue
                channel = channels[0]
            context = {"station": station} if channel.get("collection_provenance") else {}
            row = latest.get(channel["channel_id"])
            if row is None:
                rows = reader.observations(channel["gateway_id"], channel["channel_id"], limit=1, **context)
                row = rows[0] if rows else None
            current = convert(row, channel)
            if current is None:
                continue
            metric = {**current, "rule": {"metric_code": code, "binding": channel},
                      "status": "unconfigured", "history": []}
            if code == 41206 and _fresh(metric, now, code, 0, 12):
                rows = reader.observations(
                    channel["gateway_id"], channel["channel_id"],
                    since_ms=int((now - timedelta(minutes=20)).timestamp() * 1000),
                    until_ms=int(now.timestamp() * 1000) + 1, limit=80, **context,
                )
                # 排序后保留坏质量、零值和版本中断；不能筛掉坏点后拼接趋势。
                if any(not isinstance(r, dict) or not _number(r.get("observed_at_ms"))
                       or abs(r["observed_at_ms"] - now.timestamp() * 1000) > 7 * 86400000
                       for r in rows):
                    rows = []
                rows = sorted(rows, key=lambda r: r["observed_at_ms"])
                for raw in rows:
                    item = convert(raw, channel)
                    at = datetime.fromtimestamp(raw["observed_at_ms"] / 1000, ZONE).isoformat()
                    metric["history"].append({
                        "at": at, "value": item["value"] if item else None,
                        "quality": item["quality"] if item else "BAD",
                        "gap_before": False,
                    })
            metrics.append(metric)
    except MetadataRepositoryError as exc:
        if exc.status_code in (401, 403, 404):
            raise
        result = build_aeration_advice(station.station_id, [], now)
        result["reason"] = "近期历史读取暂不可用，按原安排预测"
        return result
    except (TimeoutError, ConnectionError):
        result = build_aeration_advice(station.station_id, [], now)
        result["reason"] = "近期历史读取暂不可用，按原安排预测"
        return result
    return build_aeration_advice(station.station_id, metrics, now)
