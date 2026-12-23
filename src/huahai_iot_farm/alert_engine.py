"""新预警评价器：判断水质预警何时开始、升级、恢复，盒子（网关）何时报“没有数据”。

分两层：
- 纯函数 `level_of` / `threshold_text` / `step`：不碰数据库，逐条读数推进计时。
- `evaluate(tx)`：在调用方给的事务里读提醒项和最新读数，
  写 `alerts` / `alert_logs` / `alert_evaluation_state`。
  这里只写预警和处理记录（`planned_at` 为空），不发任何通知；通知由通知规划器读处理记录后安排。

计时一律按读数自带的采集时间（observed_at），不按评价时的墙钟；同一条读数重复出现不推进任何计时。

基地天气（四期 C2）：每轮末尾调 weather_alert_rules.evaluate_stations，暴雨 / 大风 / 高温 / 作物低温，
挂基地不挂单元。

地块（四期 C1）：在用的地块每轮都评价（国标 pH 线所有地块都有），提醒项 = 自设行合并国标默认线
（soil_alert_rules.merge），只认设备上报的读数；说明文字按项的来源加“自设线：”或国标等级后缀。塘口的判断不变。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from . import soil_alert_rules, weather_alert_rules, weather_points
from .repository import FarmError

LOGGER = logging.getLogger(__name__)
# 单塘语句超时 / 拿不到锁：只跳过这口塘（它们在 psycopg 里也属于 OperationalError，须先判断）。
SKIP_ERRORS = (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable)
# 并发冲突（40001 / 40P01）和连接断开要让外层整轮重试，不能被单塘保存点吞掉。
RETRY_ERRORS = (
    psycopg.errors.SerializationFailure,
    psycopg.errors.DeadlockDetected,
    psycopg.OperationalError,
)

NORMAL, WARNING, CRITICAL = "NORMAL", "WARNING", "CRITICAL"
# 读数（或盒子数据）超过这么久没更新，就算“数据中断”。
STALE_AFTER = timedelta(minutes=30)
DEVICE_OFFLINE_AFTER = timedelta(minutes=30)
# 设备时钟偏快超过这么多的读数不可信，避免把计时锁死在未来。
FUTURE_TOLERANCE = timedelta(minutes=5)
CALIBRATED = {"VERIFIED", "AUTO_CHECKED"}
UNCALIBRATED_NOTE = "探头未校准"
RULE_CHANGED_NOTE = "因修改提醒设置关闭"
DEVICE_THRESHOLD_TEXT = "超过 30 分钟没有数据"
DEFAULT_TIMEZONE = "Asia/Shanghai"
# 指标目录里“无单位”的占位写法（如 pH 的“—”），说明文字里不写出来。
NO_UNIT = {"—", "-", "–", "无"}


# ---------------------------------------------------------------- 纯函数


def _now(value=None):
    value = value or datetime.now(UTC)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("评价时间必须含时区")
    return value.astimezone(UTC)


def instant(value):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.astimezone(UTC)


def numeric(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return parsed if parsed.is_finite() else None


def _line(item, key):
    return numeric(item.get(key))


def level_of(item, value) -> str:
    """读数相对提醒线的等级：低于下限 / 高于上限（不含等于）。"""
    value = numeric(value)
    if value is None:
        return NORMAL
    crit_low, crit_high = _line(item, "crit_low"), _line(item, "crit_high")
    if (crit_low is not None and value < crit_low) or (crit_high is not None and value > crit_high):
        return CRITICAL
    warn_low, warn_high = _line(item, "warn_low"), _line(item, "warn_high")
    if (warn_low is not None and value < warn_low) or (warn_high is not None and value > warn_high):
        return WARNING
    return NORMAL


def direction(item, value):
    """越线方向：LOW / HIGH；没越线返回 None。"""
    value = numeric(value)
    if value is None:
        return None
    lows = [x for x in (_line(item, "warn_low"), _line(item, "crit_low")) if x is not None]
    highs = [x for x in (_line(item, "warn_high"), _line(item, "crit_high")) if x is not None]
    if lows and value < max(lows):
        return "LOW"
    if highs and value > min(highs):
        return "HIGH"
    return None


def _plain(number):
    return format(number.normalize(), "f")


def threshold_text(item, level, unit, value=None) -> str:
    """越线说明（不含标题），如“低于 3 mg/L”“高于 32 ℃”。value 给出时只写实际越过的那一侧。"""
    prefix = "crit" if level == CRITICAL else "warn"
    low, high = _line(item, prefix + "_low"), _line(item, prefix + "_high")
    side = direction(item, value) if value is not None else None
    parts = []
    if low is not None and side in (None, "LOW"):
        parts.append("低于 " + _plain(low))
    if high is not None and side in (None, "HIGH"):
        parts.append("高于 " + _plain(high))
    text = " 或".join(parts)
    unit = (unit or "").strip()
    if unit in NO_UNIT:
        unit = ""
    return f"{text} {unit}" if unit and text else text


def item_text(item, level, unit, value=None) -> str:
    """提醒项的越线说明：塘口的项原样（threshold_text）；地块的项按来源加“自设线：”前缀或国标等级后缀。"""
    text = threshold_text(item, level, unit, value)
    if item.get("source") is None:
        return text
    side = direction(item, value) if value is not None else None
    return soil_alert_rules.decorate(item, level, text, side)


def recovery_window(item) -> timedelta:
    """恢复需持续回到预警线内：持续时间的一半，至少 2 分钟。"""
    return timedelta(minutes=max(2, int(item["sustain_minutes"]) / 2))


def is_trusted(reading) -> bool:
    """可信读数：质量 GOOD 且探头已确认归属本塘。校准状态不挡评价，只做附注。"""
    if not reading:
        return False
    provenance = reading.get("collection_provenance") or {}
    return reading.get("quality") == "GOOD" and provenance.get("resolution_state") == "RESOLVED"


def reading_notes(reading):
    return [] if (reading or {}).get("calibration_state") in CALIBRATED else [UNCALIBRATED_NOTE]


TIMERS = ("breach_since", "normal_since", "crit_since", "noncrit_since", "last_observed_at")
STATE_KEYS = ("breach_level", *TIMERS)


def _blank_state():
    return {"breach_level": "NONE", **{key: None for key in TIMERS}, "active": None}


def step(item, state, reading, now):
    """纯状态机：一条读数推进一次计时，返回 (新状态, 动作列表)。

    动作：("OPEN", 等级) / ("ESCALATE", "CRITICAL") / ("RECOVER", "") / ("STALE", "")。

    状态（与 farm.alert_evaluation_state 同名列，另加 active = 当前进行中预警的等级或 None）：
    - breach_level：最近一条可信读数的等级（NONE / WARNING / CRITICAL）。
    - last_observed_at：最近一条已处理的可信读数时间；不比它新的读数一律不推进。
    - breach_since / normal_since：越过预警线的起点 / 回到预警线内的起点。
    - crit_since / noncrit_since：越过严重线的起点 / 离开严重线的起点。

    去抖：越线计时只有回到线内持续满恢复窗口 R 才清零；严重计时只有离开严重线持续满 R 才清零。
    所以偶发的一两条正常（或预警）读数不打断计时，读数时好时坏只开一次、不反复恢复。
    恢复需回到线内持续满 R，且期间不能有超过 30 分钟的断档（断档后重新计时）。
    """
    now = _now(now)
    s = {**_blank_state(), **(state or {})}
    for key in TIMERS:
        s[key] = instant(s[key])
    observed = instant((reading or {}).get("observed_at"))
    if reading is None or observed is None:
        return s, [("STALE", "")]
    last = s["last_observed_at"]
    value = numeric(reading.get("value_text"))
    usable = (
        is_trusted(reading)
        and value is not None
        and (last is None or observed > last)
        and observed <= now + FUTURE_TOLERANCE
    )
    if not usable:
        return s, ([("STALE", "")] if last is None or now - last >= STALE_AFTER else [])

    actions = []
    level = level_of(item, value)
    sustain, recover = timedelta(minutes=int(item["sustain_minutes"])), recovery_window(item)
    if last is not None and observed - last > STALE_AFTER:
        # 断档太久：“持续”要连续观测，所有计时从这条读数重新开始。进行中的预警不因断档恢复或降级。
        s.update(breach_since=None, normal_since=None, crit_since=None, noncrit_since=None)
    s["last_observed_at"] = observed
    # 1、2：四个计时起点。
    if level == NORMAL:
        s["normal_since"] = s["normal_since"] or observed
    else:
        s["breach_since"] = s["breach_since"] or observed
        s["normal_since"] = None
    if level == CRITICAL:
        s["crit_since"] = s["crit_since"] or observed
        s["noncrit_since"] = None
    else:
        s["noncrit_since"] = s["noncrit_since"] or observed
    # 3：去抖清零。
    if s["normal_since"] and observed - s["normal_since"] >= recover:
        s.update(breach_since=None, crit_since=None)
    if s["noncrit_since"] and observed - s["noncrit_since"] >= recover:
        s["crit_since"] = None
    crit_held = s["crit_since"] is not None and observed - s["crit_since"] >= sustain
    active = s["active"]
    if active is None:
        # 4：未开预警，读数越线时判断开哪一级。
        if level != NORMAL:
            if crit_held:
                actions.append(("OPEN", CRITICAL))
                s["active"] = CRITICAL
            elif s["breach_since"] and observed - s["breach_since"] >= sustain:
                actions.append(("OPEN", WARNING))
                s["active"] = WARNING
    elif level == NORMAL:
        # 6：任何进行中的预警，回到线内满 R 恢复。
        if observed - s["normal_since"] >= recover:
            actions.append(("RECOVER", ""))
            s.update(active=None, breach_since=None, crit_since=None, noncrit_since=None)
    elif active == WARNING and crit_held:
        # 5：预警级就地升级；7：严重级不降级（无动作）。
        actions.append(("ESCALATE", CRITICAL))
        s["active"] = CRITICAL
    s["breach_level"] = "NONE" if level == NORMAL else level
    if now - observed >= STALE_AFTER:
        actions.append(("STALE", ""))
    return s, actions


# ---------------------------------------------------------------- 数据库编排


CODES_PER_CALL = 12  # 读数 RPC 每次最多带 12 个指标


def _skippable(error):
    """只跳过一口塘（或一批）就行的错误。并发冲突、断连要让外层整轮重试，程序错误要报出来，都不能吞。"""
    if isinstance(error, SKIP_ERRORS):
        return True
    return isinstance(error, (psycopg.Error, FarmError)) and not isinstance(error, RETRY_ERRORS)


def _latest_readings(tx, unit_ids, codes):
    """复用现有塘读数 RPC（含公司 / 塘归属校验），返回 readings 列表。测试可替换本函数。"""
    codes, readings = list(codes), []
    for start in range(0, len(codes), CODES_PER_CALL):
        facts = tx.one(
            "SELECT farm.overview_iot(%s::uuid[], '{}'::uuid[], %s::int[]) AS facts",
            ([str(u) for u in unit_ids], codes[start : start + CODES_PER_CALL]),
        )["facts"]
        readings.extend(facts.get("readings") or [])
    return readings


def _batches(units):
    """要评价的塘按基地分批，返回 [(塘号列表, 要查的指标)]；塘口和地块看的指标不同，分开成批。

    指标取这一批的并集，只求不少查：地块一律带上国标默认线的指标，用不用由 _evaluate_unit 按本塘开启的项定。
    """
    batches = {}
    for unit in units:
        codes = set(unit["enabled_codes"])
        if unit["unit_type"] == "FIELD":
            codes.update(soil_alert_rules.DEFAULT_METRICS)
        if codes:
            unit_ids, wanted = batches.setdefault((unit["station_id"], unit["unit_type"]), ([], set()))
            unit_ids.append(str(unit["unit_id"]))
            wanted.update(codes)
    return [(unit_ids, sorted(wanted)) for unit_ids, wanted in batches.values()]


def _read_ahead(tx, units):
    """逐塘评价之前，按基地（塘口、地块分开）一次取回这些塘的最新读数：{unit_id: (查过的指标, 本塘读数)}。

    读数 RPC 每调用一次，都要先把塘所在基地的采集通道整个算一遍；逐塘调用时塘越多越慢，所以按基地合起来查。
    - 在拿每塘的锁之前就取，不影响结果：service.run 的事务是 SERIALIZABLE，快照在第一条语句就定了，
      读数 RPC 里也只用 now()（事务开始时刻），先取和轮到这口塘再取，看到的是同一份数据。
    - 某个基地取数出错（RPC 的范围校验是整批的，一口塘读不了就整批拒绝）时不收这一批，
      轮到这些塘时各自单独取，出错的那口仍只跳过它自己。
    """
    found = {}
    for unit_ids, codes in _batches(units):
        try:
            with tx.connection.transaction():
                readings = _latest_readings(tx, unit_ids, codes)
        except Exception as error:
            if not _skippable(error):
                raise
            LOGGER.warning(
                "预警评价按基地取读数出错，这一批改为逐塘取 organization=%s units=%s",
                tx.org,
                len(unit_ids),
                exc_info=True,
            )
            continue
        batch = {unit_id: (frozenset(codes), []) for unit_id in unit_ids}
        for reading in readings:
            if str(reading.get("unit_id")) in batch:
                batch[str(reading["unit_id"])][1].append(reading)
        found.update(batch)
    return found


def _device_last_data(tx, gateway_ids):
    if not gateway_ids:
        return {}
    rows = tx.all("SELECT * FROM farm.device_last_data(%s::uuid[])", ([str(g) for g in gateway_ids],))
    return {str(r["gateway_id"]): r for r in rows}


def _lock(tx, key):
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))


def _metric_unit(code, readings):
    try:
        from huahai_iot.metric_catalog import current_snapshot

        metric = current_snapshot().get_metric(code)
        if metric is not None and getattr(metric, "unit", None) is not None:
            return metric.unit
    except Exception:  # 目录未加载时退回读数自带单位
        pass
    for r in readings:
        if r.get("unit"):
            return r["unit"]
    return ""


def _clock_text(at, timezone):
    if at is None:
        return None
    try:
        zone = ZoneInfo(timezone or DEFAULT_TIMEZONE)
    except Exception:
        zone = ZoneInfo(DEFAULT_TIMEZONE)
    return instant(at).astimezone(zone).strftime("%H:%M")


def _iso(value):
    value = instant(value)
    return value.isoformat() if value else None


RANK = {NORMAL: 0, WARNING: 1, CRITICAL: 2}


def _pick(item, readings):
    """同塘同指标可能有多个探头：取最新的可信读数（同一时刻取最差）；没有可信的就交最新的给状态机忽略。"""
    if not readings:
        return None
    trusted = [r for r in readings if is_trusted(r) and instant(r.get("observed_at"))]
    pool = trusted or [r for r in readings if instant(r.get("observed_at"))]
    if not pool:
        return readings[0]
    return max(pool, key=lambda r: (instant(r.get("observed_at")), RANK[level_of(item, r.get("value_text"))]))


def _log(tx, alert, kind, now, *, note=None, payload=None):
    tx.execute(
        """INSERT INTO farm.alert_logs(organization_id,alert_id,at,kind,note,payload)
        VALUES(%s,%s,%s,%s,%s,%s)""",
        (tx.org, alert["alert_id"], now, kind, note, Jsonb(payload or {})),
    )


def _insert_alert(tx, values):
    """插入进行中的预警；被并发评价抢先时返回 (已有那条, False)。部分唯一索引兜底。"""
    try:
        with tx.connection.transaction():
            return tx.insert("alerts", values), True
    except psycopg.errors.UniqueViolation:
        if values["kind"] == "WATER":
            row = tx.one(
                """SELECT * FROM farm.alerts WHERE organization_id=%s AND kind='WATER' AND condition='ACTIVE'
                AND unit_id=%s AND metric_code=%s""",
                (tx.org, values["unit_id"], values["metric_code"]),
            )
        else:
            row = tx.one(
                """SELECT * FROM farm.alerts WHERE organization_id=%s AND kind='DEVICE' AND condition='ACTIVE'
                AND gateway_id=%s""",
                (tx.org, values["gateway_id"]),
            )
        return row, False


def _close_rule_changed(tx, alert, now, reason):
    tx.execute(
        """UPDATE farm.alerts SET condition='CLOSED',closed_reason='RULE_CHANGED',revision=revision+1
        WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE'""",
        (tx.org, alert["alert_id"]),
    )
    _log(
        tx,
        alert,
        "RULE_CHANGED",
        now,
        note=RULE_CHANGED_NOTE,
        payload={
            "kind": alert["kind"],
            "reason": reason,
            "metric_code": alert.get("metric_code"),
            "unit_id": str(alert["unit_id"]) if alert.get("unit_id") else None,
            "gateway_id": str(alert["gateway_id"]) if alert.get("gateway_id") else None,
        },
    )


def _save_state(tx, unit_id, code, before, after):
    if before is not None and all(before.get(k) == after.get(k) for k in STATE_KEYS):
        return
    tx.execute(
        """INSERT INTO farm.alert_evaluation_state
        (organization_id,unit_id,metric_code,breach_level,breach_since,normal_since,crit_since,noncrit_since,
        last_observed_at,updated_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp())
        ON CONFLICT(organization_id,unit_id,metric_code) DO UPDATE SET breach_level=excluded.breach_level,
        breach_since=excluded.breach_since,normal_since=excluded.normal_since,crit_since=excluded.crit_since,
        noncrit_since=excluded.noncrit_since,last_observed_at=excluded.last_observed_at,
        updated_at=excluded.updated_at""",
        (tx.org, unit_id, code, *(after[k] for k in STATE_KEYS)),
    )


def _data_interrupted(tx, alert, last_observed, timezone, now):
    """进行中的水质预警读数中断：不关闭，只在处理记录里附注一次“数据中断，最后读数 hh:mm”。"""
    stamp = _iso(last_observed)
    # 一次中断只附注一次：最近一条中断附注之后没有采集时间更晚的读数，就还是同一次中断
    # （断档期间补传的旧读数不算恢复）。
    previous = tx.one(
        """SELECT at FROM farm.alert_logs WHERE organization_id=%s AND alert_id=%s AND kind='NOTE'
        AND payload->>'reason'='DATA_INTERRUPTED' ORDER BY at DESC LIMIT 1""",
        (tx.org, alert["alert_id"]),
    )
    if previous and (last_observed is None or instant(last_observed) <= instant(previous["at"])):
        return
    clock = _clock_text(last_observed, timezone)
    text = f"数据中断，最后读数 {clock}" if clock else "数据中断"
    _log(
        tx,
        alert,
        "NOTE",
        now,
        note=text,
        payload={"reason": "DATA_INTERRUPTED", "last_observed_at": stamp, "text": text},
    )


def _evaluate_item(tx, unit, item, readings, alert, prior, now, counts):
    code = item["metric_code"]
    mine = [r for r in readings if r.get("metric_code") == code]
    reading = _pick(item, mine)
    state = None
    if prior is not None:
        state = {k: prior[k] for k in STATE_KEYS}
    state_in = {**(state or _blank_state()), "active": alert["severity"] if alert else None}
    after, actions = step(item, state_in, reading, now)
    value = numeric((reading or {}).get("value_text"))
    unit_text = _metric_unit(code, mine)
    notes = reading_notes(reading)
    fresh = reading is not None and after["last_observed_at"] != instant(state_in["last_observed_at"])
    base = {
        "kind": "WATER",
        "metric_code": code,
        "unit_id": str(unit["unit_id"]),
        "value": str(value) if value is not None else None,
        "observed_at": _iso((reading or {}).get("observed_at")),
        "notes": notes,
    }
    for kind, level in actions:
        if kind == "OPEN":
            text = item_text(item, level, unit_text, value)
            gateway = (reading or {}).get("gateway_id")
            row, created = _insert_alert(
                tx,
                {
                    "organization_id": tx.org,
                    "unit_id": unit["unit_id"],
                    "station_id": unit["station_id"],
                    "kind": "WATER",
                    "metric_code": code,
                    "severity": level,
                    "peak_value": value,
                    "last_value": value,
                    "threshold_text": text,
                    "opened_at": now,
                    "critical_since": now if level == CRITICAL else None,
                    "gateway_id": gateway,
                },
            )
            alert = row
            if created:
                counts["opened"] += 1
                _log(
                    tx,
                    alert,
                    "OPENED",
                    now,
                    payload={
                        **base,
                        "severity": level,
                        "threshold_text": text,
                        "gateway_id": gateway,
                        "breach_since": _iso(state_in["breach_since"])
                        or _iso((reading or {}).get("observed_at")),
                    },
                )
            else:
                after["active"] = alert["severity"] if alert else None
        elif kind == "ESCALATE" and alert is not None and alert["severity"] == WARNING:
            text = item_text(item, CRITICAL, unit_text, value)
            alert = (
                tx.one(
                    """UPDATE farm.alerts SET severity='CRITICAL',threshold_text=%s,revision=revision+1,
                critical_since=coalesce(critical_since,%s)
                WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE' RETURNING *""",
                    (text, now, tx.org, alert["alert_id"]),
                )
                or alert
            )
            counts["escalated"] += 1
            _log(
                tx,
                alert,
                "ESCALATED",
                now,
                payload={**base, "from": WARNING, "severity": CRITICAL, "threshold_text": text},
            )
        elif kind == "RECOVER" and alert is not None:
            tx.execute(
                """UPDATE farm.alerts SET condition='RECOVERED',recovered_at=%s,
                last_value=coalesce(%s,last_value),
                revision=revision+1 WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE'""",
                (now, value, tx.org, alert["alert_id"]),
            )
            counts["recovered"] += 1
            _log(
                tx,
                alert,
                "RECOVERED",
                now,
                payload={
                    **base,
                    "severity": alert["severity"],
                    "normal_since": _iso(after["normal_since"]),
                },
            )
            alert = None
        elif kind == "STALE" and alert is not None:
            _data_interrupted(tx, alert, after["last_observed_at"], unit.get("business_timezone"), now)
    if (
        alert is not None
        and fresh
        and value is not None
        and not any(k in ("OPEN", "RECOVER") for k, _ in actions)
    ):
        # 进行中：刷新最新值、最差值与提醒线说明（改了提醒线时说明跟着变）；
        # 不涨 revision，免得打断“我来处理”。
        side = direction(item, alert["peak_value"]) or direction(item, value)
        peak = alert["peak_value"]
        if peak is None:
            peak = value
        elif side == "LOW":
            peak = min(peak, value)
        elif side == "HIGH":
            peak = max(peak, value)
        text = item_text(item, alert["severity"], unit_text, peak)
        tx.execute(
            """UPDATE farm.alerts SET last_value=%s,peak_value=%s,threshold_text=%s
            WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE'""",
            (value, peak, text, tx.org, alert["alert_id"]),
        )
    _save_state(tx, unit["unit_id"], code, state, after)


def _field_defaults(tx, unit):
    profile = tx.one(
        """SELECT soil_texture,field_capacity_pct,updated_at FROM farm.field_profiles
        WHERE organization_id=%s AND unit_id=%s""",
        (tx.org, unit["unit_id"]),
    )
    return soil_alert_rules.default_items({**unit, "organization_id": tx.org}, profile)


def _evaluate_unit(tx, unit, now, counts, ahead=None):
    """评价一口塘；返回本塘读数（供找盒子用）和开始盯这口塘的时间，没有开启的提醒项返回 None。

    ahead：_read_ahead 已经取好的 (查过的指标, 本塘读数)；没有，或没查全本塘开启的指标，就在这里单独取。
    """
    unit_id = unit["unit_id"]
    items = {
        r["metric_code"]: r
        for r in tx.all(
            "SELECT * FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s", (tx.org, unit_id)
        )
    }
    field = unit.get("unit_type") == "FIELD"
    if field:
        # 地块：国标默认线临时合进来；自设行（不论开没开）为准。下面“不在开启项里就关闭”按合并后的结果判断。
        items = soil_alert_rules.merge(items, _field_defaults(tx, unit))
    active = {
        r["metric_code"]: r
        for r in tx.all(
            """SELECT * FROM farm.alerts WHERE organization_id=%s AND unit_id=%s AND kind='WATER'
            AND condition='ACTIVE' FOR UPDATE""",
            (tx.org, unit_id),
        )
    }
    states = {
        r["metric_code"]: r
        for r in tx.all(
            "SELECT * FROM farm.alert_evaluation_state WHERE organization_id=%s AND unit_id=%s",
            (tx.org, unit_id),
        )
    }
    enabled = {code: item for code, item in items.items() if item["enabled"]}
    for code, alert in active.items():
        if code not in enabled:
            _close_rule_changed(tx, alert, now, "ITEM_DISABLED" if code in items else "ITEM_DELETED")
    stale_codes = [code for code in states if code not in enabled]
    if stale_codes:
        # 停用 / 删除后计时清零，重新开启时从头算。
        tx.execute(
            """DELETE FROM farm.alert_evaluation_state WHERE organization_id=%s AND unit_id=%s
            AND metric_code=ANY(%s::int[])""",
            (tx.org, unit_id, stale_codes),
        )
    if not enabled:
        return None
    if ahead is not None and ahead[0].issuperset(enabled):
        # 按基地取的是各塘指标的并集：只留本塘开启的，否则会多盯几个盒子
        readings = [r for r in ahead[1] if r.get("metric_code") in enabled]
    else:
        readings = [
            r
            for r in _latest_readings(tx, [unit_id], sorted(enabled))
            if str(r.get("unit_id")) == str(unit_id)
        ]
    if field:
        readings = [r for r in readings if r.get("source_type") == "DEVICE"]  # 只认设备上报的读数
    for code in sorted(enabled):
        _evaluate_item(tx, unit, enabled[code], readings, active.get(code), states.get(code), now, counts)
    watched_since = min(instant(i["updated_at"]) or instant(i["created_at"]) for i in enabled.values())
    return readings, watched_since


def evaluate(tx, *, now=None, interval_seconds=None):
    """一轮评价（一个公司一个事务）。返回本轮计数。

    读数先按基地一次取回（_read_ahead），再逐塘评价。每口塘在自己的保存点里评价：
    某口塘读数出错只跳过这口塘（计入 failed_units），不拖垮整个公司这一轮。
    """
    tx.require("iot.alerts.read")
    tx.require("iot.telemetry.read")
    now = _now(now)
    counts = {
        "units": 0,
        "opened": 0,
        "escalated": 0,
        "recovered": 0,
        "device_opened": 0,
        "device_recovered": 0,
        "failed_units": 0,
        "weather_opened": 0,
        "weather_recovered": 0,
    }
    scope, params = tx.scope_sql("unit", "u")
    units = tx.all(
        f"""SELECT u.unit_id,u.station_id,ss.business_timezone,u.unit_type,u.created_at,
        (u.status='ACTIVE' AND s.status='ACTIVE') AS live,
        ARRAY(SELECT i.metric_code FROM farm.alert_items i WHERE i.organization_id=u.organization_id
              AND i.unit_id=u.unit_id AND i.enabled) AS enabled_codes
        FROM farm.production_units u JOIN iot.stations s ON s.station_id=u.station_id
        LEFT JOIN farm.site_settings ss ON ss.station_id=u.station_id AND ss.organization_id=u.organization_id
        WHERE u.organization_id=%s AND ({scope}) AND (
          EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=u.organization_id
                 AND i.unit_id=u.unit_id AND i.enabled)
          OR (u.unit_type='FIELD' AND u.status='ACTIVE')
          OR EXISTS(SELECT 1 FROM farm.alerts a
                 WHERE a.organization_id=u.organization_id AND a.unit_id=u.unit_id
                 AND a.condition='ACTIVE'))
        ORDER BY u.unit_id""",
        [tx.org, *params],
    )
    gateways = {}  # gateway_id -> {"units": {unit_id: station_id}, "watched_since": 最早开始盯的时间}
    enabled_units, untouched_units = set(), set()
    ahead = _read_ahead(tx, [u for u in units if u["live"]])
    for unit in units:
        unit_id = str(unit["unit_id"])
        if not unit["live"]:
            untouched_units.add(unit_id)
            continue  # 停用的塘 / 基地不评价，进行中的预警（含盒子离线）保持原样
        _lock(tx, f"alert-evaluate:{tx.org}:{unit_id}")
        local = dict.fromkeys(counts, 0)
        try:
            with tx.connection.transaction():
                result = _evaluate_unit(tx, unit, now, local, ahead.get(unit_id))
        except Exception as error:  # 只吞单塘可跳过的错误，其余原样抛出
            if not _skippable(error):
                raise
            LOGGER.warning("预警评价跳过一口塘 organization=%s unit=%s", tx.org, unit_id, exc_info=True)
            counts["failed_units"] += 1
            untouched_units.add(unit_id)
            continue
        for key, value in local.items():
            counts[key] += value
        if result is None:
            continue
        readings, watched_since = result
        counts["units"] += 1
        enabled_units.add(unit_id)
        for r in readings:
            if r.get("gateway_id"):
                entry = gateways.setdefault(
                    str(r["gateway_id"]), {"units": {}, "watched_since": watched_since}
                )
                entry["units"][unit_id] = unit["station_id"]
                entry["watched_since"] = min(entry["watched_since"], watched_since)
    _evaluate_devices(tx, gateways, enabled_units, untouched_units, scope, params, now, counts)
    # 新加的气象探头先算进基地气象来源，这一轮的天气预警就能用上
    weather_points.apply_all(tx)
    # 四期 C2：基地天气预警（每个基地一个保存点，出错只跳过这个基地，计入 failed_units）
    weather_alert_rules.evaluate_stations(tx, now, counts)
    if counts["failed_units"] and not counts["units"]:
        # 尝试的塘全部失败：这一轮不能算“在监测”，不记心跳，大屏/总览随后显示监测中断（STALE）。
        LOGGER.error(
            "预警评价本轮所有塘都失败，不记心跳 organization=%s failed=%s", tx.org, counts["failed_units"]
        )
    else:
        _heartbeat(tx, counts["units"], interval_seconds)
    return counts


def _heartbeat(tx, units, interval_seconds):
    """本轮评价成功（事务提交后才可见）的心跳：时间取数据库时钟，与调用者传入的 now 无关。"""
    tx.execute(
        """INSERT INTO farm.alert_evaluator_heartbeat
        (organization_id,last_evaluated_at,interval_seconds,units)
        VALUES(%s,clock_timestamp(),%s,%s)
        ON CONFLICT(organization_id) DO UPDATE SET last_evaluated_at=excluded.last_evaluated_at,
        interval_seconds=excluded.interval_seconds,units=excluded.units""",
        (tx.org, interval_seconds if interval_seconds else 30, units),
    )


def _evaluate_devices(tx, gateways, enabled_units, untouched_units, scope, params, now, counts):
    """盒子离线预警：只看“下面有已开启提醒项的塘”的盒子，每个盒子同时只有一条。

    开：最后一条数据（从未有数据时用最后上线时间）与“开始盯这些塘的时间”取较晚者，距今满 30 分钟。
    恢复：必须真的收到 30 分钟内的新数据。
    """
    existing = {
        str(r["gateway_id"]): r
        for r in tx.all(
            f"""SELECT a.* FROM farm.alerts a JOIN farm.production_units u
        ON u.organization_id=a.organization_id AND u.unit_id=a.unit_id
        WHERE a.organization_id=%s AND a.kind='DEVICE' AND a.condition='ACTIVE' AND ({scope})""",
            [tx.org, *params],
        )
    }
    ids = sorted(set(gateways) | set(existing))
    last = _device_last_data(tx, ids)
    for gateway_id in ids:
        _lock(tx, f"alert-device:{tx.org}:{gateway_id}")
        alert = tx.one(
            """SELECT * FROM farm.alerts WHERE organization_id=%s AND kind='DEVICE' AND condition='ACTIVE'
            AND gateway_id=%s FOR UPDATE""",
            (tx.org, gateway_id),
        )
        seen = last.get(gateway_id) or {}
        observed = instant(seen.get("last_observed_at"))
        fresh = observed is not None and now - observed < DEVICE_OFFLINE_AFTER
        served = gateways.get(gateway_id)
        if served is None:
            if alert is None or str(alert["unit_id"]) in untouched_units:
                continue
            if str(alert["unit_id"]) not in enabled_units:
                # 盒子所在塘的提醒全部停用 / 删除：这条离线预警没有意义了。
                _close_rule_changed(tx, alert, now, "NO_ENABLED_ITEMS")
                continue
        payload = {
            "kind": "DEVICE",
            "gateway_id": gateway_id,
            "last_observed_at": _iso(observed),
            "last_seen_at": _iso(seen.get("last_seen_at")),
        }
        if (
            alert is not None
            and served is not None
            and str(alert["unit_id"]) not in served["units"]
            and str(alert["unit_id"]) not in untouched_units
        ):
            # 原塘不再由这个盒子服务（停用提醒或盒子搬塘）：改挂到它现在服务的塘，接收人和权限跟着走。
            unit_id = sorted(served["units"])[0]
            alert = tx.one(
                """UPDATE farm.alerts SET unit_id=%s,station_id=%s WHERE organization_id=%s AND alert_id=%s
                RETURNING *""",
                (unit_id, served["units"][unit_id], tx.org, alert["alert_id"]),
            )
        if alert is None and served is not None and not fresh:
            reference = [
                x for x in (observed or instant(seen.get("last_seen_at")), served["watched_since"]) if x
            ]
            if reference and now - max(reference) < DEVICE_OFFLINE_AFTER:
                continue
            unit_ids = sorted(served["units"])
            row, created = _insert_alert(
                tx,
                {
                    "organization_id": tx.org,
                    "unit_id": unit_ids[0],
                    "station_id": served["units"][unit_ids[0]],
                    "kind": "DEVICE",
                    "severity": WARNING,
                    "threshold_text": DEVICE_THRESHOLD_TEXT,
                    "opened_at": now,
                    "gateway_id": gateway_id,
                },
            )
            if created:
                counts["device_opened"] += 1
                _log(
                    tx,
                    row,
                    "OPENED",
                    now,
                    payload={
                        **payload,
                        "severity": WARNING,
                        "unit_ids": unit_ids,
                        "threshold_text": DEVICE_THRESHOLD_TEXT,
                    },
                )
        elif fresh and alert is not None:
            tx.execute(
                """UPDATE farm.alerts SET condition='RECOVERED',recovered_at=%s,revision=revision+1
                WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE'""",
                (now, tx.org, alert["alert_id"]),
            )
            counts["device_recovered"] += 1
            _log(tx, alert, "RECOVERED", now, payload=payload)
