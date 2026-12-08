"""基地天气预警（四期“数据约定 C2”）：暴雨、大风、高温、作物低温。

分两层：
- 纯函数 `cold_line` / `judge`：不碰数据库，按本轮评价时刻为终点的窗口判断开、升、恢复。
- `evaluate_stations(tx, now, counts)`：由 alert_engine.evaluate 在每轮末尾调用；只评价本公司“配了气象站测点、
  基地在用、基地里至少有一个在用单元”的基地。每个基地一个保存点（出错只跳过这个基地，计入 failed_units），
  加锁 alert-weather:{org}:{station}。气象站配置取消、基地停用或基地里已没有在用单元时，
  进行中的天气预警关闭（原因 WEATHER_SOURCE_REMOVED / STATION_INACTIVE）。
  写库和处理记录（OPENED / ESCALATED / RECOVERED / CLOSED）照 alert_engine._evaluate_item 的写法，
  现有提醒规划器不用改就能接上。

线和标准编号只在 ai_report_standards.py；读数的合格筛法和近 24 小时雨量与“气象实测”（weather_observed）
同一套。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from decimal import Decimal

import psycopg
from psycopg.types.json import Jsonb

from . import weather_observed
from .ai_report_rain import LOCAL
from .ai_report_standards import (
    COLD_ALERT_LINES,
    COLD_ALERT_MONTHS,
    COLD_ALERT_STANDARDS,
    COLD_RULE_CROPS_ORDER,
    CROP_COLD_NAMES,
    HEAT_ALERT,
    RAIN_ALERT,
    STANDARDS,
    TOMATO_ALERT,
    TOMATO_CROP,
    WIND_ALERT,
    WIND_ALERT_LEVELS,
)
from .repository import FarmError

LOGGER = logging.getLogger(__name__)

HAZARDS = ("RAIN", "WIND", "HEAT", "COLD")
# 每种灾害记在哪个平台指标上（farm.alerts.metric_code）
CODES = {"RAIN": 41117, "WIND": 41104, "HEAT": 41101, "COLD": 41101}
OPEN_WARNING, OPEN_CRITICAL, RECOVER = "OPEN_WARNING", "OPEN_CRITICAL", "RECOVER"
WARNING, CRITICAL = "WARNING", "CRITICAL"
# 开始看最近 10 分钟，恢复看最近 30 分钟（“建造者替用户定的”第 2 条）
OPEN_WINDOW = timedelta(minutes=10)
RECOVER_WINDOW = timedelta(minutes=30)
# 高温、低温要“全部到线”时至少这么多条
MIN_ROWS = 2
# 关闭原因（中文见 alert_cases.CLOSE_REASONS）
CROP_LINE_ENDED = "CROP_LINE_ENDED"
WEATHER_SOURCE_REMOVED = "WEATHER_SOURCE_REMOVED"
# 用户 12-08 定：基地停用、或基地里已没有在用单元（不再评价）时，进行中的天气预警关闭
STATION_INACTIVE = "STATION_INACTIVE"
CLOSE_NOTES = {
    CROP_LINE_ENDED: "作物低温线已不适用",
    WEATHER_SOURCE_REMOVED: "基地气象站已取消",
    STATION_INACTIVE: "基地已停用",
}
# 单个基地语句超时 / 拿不到锁：只跳过这个基地；并发冲突和断连让外层整轮重试（同 alert_engine）
SKIP_ERRORS = (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable)
RETRY_ERRORS = (
    psycopg.errors.SerializationFailure,
    psycopg.errors.DeadlockDetected,
    psycopg.OperationalError,
)


def _plain(number: Decimal) -> str:
    return format(number.normalize(), "f")


# ---------------------------------------------------------------- 低温线


def cold_lines(crops: set[str], day: date) -> dict[str, Decimal]:
    """{作物编码: 这一天适用的低温线}；荔枝、龙眼只在 11 月到次年 3 月，圣女果全年，其他作物没有线。"""
    lines = {}
    for crop in crops:
        if crop in COLD_ALERT_LINES and day.month in COLD_ALERT_MONTHS:
            lines[crop] = COLD_ALERT_LINES[crop]
        elif crop == TOMATO_CROP:
            lines[crop] = TOMATO_ALERT[0]
    return lines


def cold_line(crops: set[str], day: date) -> tuple[Decimal, list[str]] | None:
    """基地的低温线：适用的线里取最高的一条，返回 (线, 适用这条线的作物中文名)；没有适用的线返回 None。"""
    lines = cold_lines(crops, day)
    if not lines:
        return None
    top = max(lines.values())
    return top, [CROP_COLD_NAMES[c] for c in COLD_RULE_CROPS_ORDER if lines.get(c) == top]


# ---------------------------------------------------------------- 说明文字


def rain_text(severity: str) -> str:
    line = RAIN_ALERT[1] if severity == CRITICAL else RAIN_ALERT[0]
    grade = "大暴雨" if severity == CRITICAL else "暴雨"
    return f"近 24 小时雨量 ≥ {_plain(line)} mm（{grade}，参照 {STANDARDS['RAIN'][0]}）"


def wind_text(severity: str) -> str:
    index = 1 if severity == CRITICAL else 0
    line, level = WIND_ALERT[index], WIND_ALERT_LEVELS[index]
    return f"瞬时风速 ≥ {_plain(line)} m/s（参照 {level} 级，{STANDARDS['WIND'][0]}）"


def heat_text() -> str:
    return f"气温 ≥ {_plain(HEAT_ALERT)} ℃（参照 {STANDARDS['HOT'][0]}）"


def cold_text(severity: str, lines: dict[str, Decimal], reached: Decimal | None = None) -> str:
    """低温：写明到线的作物和各自的标准。reached 给出时只写这个值到了线的作物（值 ≤ 线），
    一种都没到时写基地里最高的那条线。严重只有圣女果中霜冻。"""
    if severity == CRITICAL:
        line, code = format(TOMATO_ALERT[1], "f"), STANDARDS["TOMATO_FROST"][0]
        return f"气温低于 {line} ℃，圣女果中霜冻（参照 {code}）"
    if not lines:
        return "气温到达作物低温线"
    hit = {c: line for c, line in lines.items() if reached is None or reached <= line}
    if not hit:
        top = max(lines.values())
        hit = {c: line for c, line in lines.items() if line == top}
    parts = []
    for line in sorted(set(hit.values()), reverse=True):
        crops = [c for c in COLD_RULE_CROPS_ORDER if hit.get(c) == line]
        names = "、".join(CROP_COLD_NAMES[c] for c in crops)
        standards = "、".join(dict.fromkeys(COLD_ALERT_STANDARDS[c] for c in crops))
        what = "轻霜冻线" if crops == [TOMATO_CROP] else "寒害临界温度"
        if TOMATO_CROP in crops and len(crops) > 1:
            what = "低温线"
        parts.append(f"气温 ≤ {format(line, 'f')} ℃，达到{names}{what}（参照 {standards}）")
    return "；".join(parts)


def hazard_text(hazard: str, severity: str, lines: dict[str, Decimal] | None = None, value=None) -> str:
    if hazard == "RAIN":
        return rain_text(severity)
    if hazard == "WIND":
        return wind_text(severity)
    if hazard == "HEAT":
        return heat_text()
    return cold_text(severity, lines or {}, value)


# ---------------------------------------------------------------- 判断（纯函数）


def recent(rows, code: int, *, now: datetime, window: timedelta) -> list[Decimal]:
    """[now - window, now] 里这个指标的合格读数值（按时间先后）；筛法同“气象实测”。"""
    name = weather_observed.CODE_NAMES[code]
    found = [
        (at, value)
        for item, _point, at, value in weather_observed.accepted(rows, now - window, now)
        if item == name
    ]
    return [value for _, value in sorted(found, key=lambda r: r[0])]


def judge(
    hazard: str,
    rows: list[dict],
    *,
    now: datetime,
    line: Decimal | None = None,
    tomato: bool = False,
) -> tuple[str | None, Decimal | None, str | None]:
    """本轮判断：(动作 OPEN_WARNING / OPEN_CRITICAL / RECOVER / None, 本轮值, 文字)。

    动作是“本轮读数落在哪一档”：评价器据此开（没有进行中的）、升（进行中是预警级、本轮严重）、恢复，
    进行中的预警遇到 None 或同档只刷新数值。读数不够时返回 None（不开、不恢复）。
    本轮值：暴雨取近 24 小时雨量，大风、高温取窗口内最大，低温取窗口内最小。
    文字是本档的说明（低温不知道作物，只写线；作物写法由评价器用 cold_text 补上）。
    """
    if now.tzinfo is None:
        raise ValueError("now 必须带时区")
    rows = list(rows)
    if hazard == "RAIN":
        total, _incomplete = weather_observed.rain_total(rows, now=now)
        if total is None:
            return None, None, None
        if total >= RAIN_ALERT[1]:
            return OPEN_CRITICAL, total, rain_text(CRITICAL)
        if total >= RAIN_ALERT[0]:
            return OPEN_WARNING, total, rain_text(WARNING)
        return RECOVER, total, None
    code = CODES[hazard]
    opening = recent(rows, code, now=now, window=OPEN_WINDOW)
    closing = recent(rows, code, now=now, window=RECOVER_WINDOW)
    if hazard == "WIND":
        value = max(opening) if opening else (max(closing) if closing else None)
        if opening and max(opening) >= WIND_ALERT[1]:
            return OPEN_CRITICAL, value, wind_text(CRITICAL)
        if opening and max(opening) >= WIND_ALERT[0]:
            return OPEN_WARNING, value, wind_text(WARNING)
        if closing and max(closing) < WIND_ALERT[0]:
            return RECOVER, value, None
        return None, value, None
    if hazard == "HEAT":
        value = max(opening) if opening else (max(closing) if closing else None)
        if len(opening) >= MIN_ROWS and min(opening) >= HEAT_ALERT:
            return OPEN_WARNING, value, heat_text()
        if len(closing) >= MIN_ROWS and max(closing) < HEAT_ALERT:
            return RECOVER, value, None
        return None, value, None
    if hazard == "COLD":
        value = min(opening) if opening else (min(closing) if closing else None)
        if line is None:
            return None, value, None
        if len(opening) >= MIN_ROWS and max(opening) <= line:
            if tomato and max(opening) < TOMATO_ALERT[1]:
                return OPEN_CRITICAL, value, cold_text(CRITICAL, {})
            return OPEN_WARNING, value, f"气温 ≤ {format(line, 'f')} ℃"
        if len(closing) >= MIN_ROWS and min(closing) > line:
            return RECOVER, value, None
        return None, value, None
    raise ValueError(f"未知灾害：{hazard}")


# ---------------------------------------------------------------- 数据库编排


def _lock(tx, key):
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))


def _log(tx, alert, kind, now, *, note=None, payload=None):
    tx.execute(
        """INSERT INTO farm.alert_logs(organization_id,alert_id,at,kind,note,payload)
        VALUES(%s,%s,%s,%s,%s,%s)""",
        (tx.org, alert["alert_id"], now, kind, note, Jsonb(payload or {})),
    )


def _close(tx, alert, now, reason):
    tx.execute(
        """UPDATE farm.alerts SET condition='CLOSED',closed_reason=%s,revision=revision+1
        WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE'""",
        (reason, tx.org, alert["alert_id"]),
    )
    _log(
        tx,
        alert,
        "CLOSED",
        now,
        note=CLOSE_NOTES[reason],
        payload={"kind": "WEATHER", "hazard": alert["hazard"], "reason": reason},
    )


def _insert(tx, values):
    """插入进行中的天气预警；被并发评价抢先时返回 (已有那条, False)。部分唯一索引兜底。"""
    try:
        with tx.connection.transaction():
            return tx.insert("alerts", values), True
    except psycopg.errors.UniqueViolation:
        row = tx.one(
            """SELECT * FROM farm.alerts WHERE organization_id=%s AND kind='WEATHER' AND condition='ACTIVE'
            AND station_id=%s AND hazard=%s""",
            (tx.org, values["station_id"], values["hazard"]),
        )
        return row, False


def _worse(hazard, peak, value):
    if peak is None:
        return value
    return min(peak, value) if hazard == "COLD" else max(peak, value)


def _apply(tx, station_id, hazard, alert, action, value, text, lines, now, counts):
    base = {
        "kind": "WEATHER",
        "hazard": hazard,
        "metric_code": CODES[hazard],
        "station_id": str(station_id),
        "value": str(value) if value is not None else None,
    }
    if alert is None:
        if action not in (OPEN_WARNING, OPEN_CRITICAL):
            return
        severity = CRITICAL if action == OPEN_CRITICAL else WARNING
        if hazard == "COLD":
            text = cold_text(severity, lines, value)
        row, created = _insert(
            tx,
            {
                "organization_id": tx.org,
                "unit_id": None,
                "station_id": station_id,
                "kind": "WEATHER",
                "hazard": hazard,
                "metric_code": CODES[hazard],
                "severity": severity,
                "peak_value": value,
                "last_value": value,
                "threshold_text": text,
                "opened_at": now,
                "critical_since": now if severity == CRITICAL else None,
            },
        )
        if created:
            counts["weather_opened"] += 1
            _log(tx, row, "OPENED", now, payload={**base, "severity": severity, "threshold_text": text})
        return
    if action == RECOVER:
        tx.execute(
            """UPDATE farm.alerts SET condition='RECOVERED',recovered_at=%s,
            last_value=coalesce(%s,last_value),revision=revision+1
            WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE'""",
            (now, value, tx.org, alert["alert_id"]),
        )
        counts["weather_recovered"] += 1
        _log(tx, alert, "RECOVERED", now, payload={**base, "severity": alert["severity"]})
        return
    if action == OPEN_CRITICAL and alert["severity"] == WARNING:
        text = cold_text(CRITICAL, lines) if hazard == "COLD" else text
        alert = (
            tx.one(
                """UPDATE farm.alerts SET severity='CRITICAL',threshold_text=%s,revision=revision+1,
                critical_since=coalesce(critical_since,%s),last_value=%s,peak_value=%s
                WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE' RETURNING *""",
                (text, now, value, _worse(hazard, alert["peak_value"], value), tx.org, alert["alert_id"]),
            )
            or alert
        )
        counts["escalated"] += 1
        payload = {**base, "from": WARNING, "severity": CRITICAL, "threshold_text": text}
        _log(tx, alert, "ESCALATED", now, payload=payload)
        return
    if value is None:
        return
    # 进行中：刷新本轮值和最极端值；严重不降级。低温的作物说明跟着最极端值（作物换了也跟着变）。
    peak = _worse(hazard, alert["peak_value"], value)
    text = alert["threshold_text"]
    if hazard == "COLD" and alert["severity"] == WARNING:
        text = cold_text(WARNING, lines, peak)
    # 不涨 revision，免得打断“我来处理”（同 alert_engine）
    tx.execute(
        """UPDATE farm.alerts SET last_value=%s,peak_value=%s,threshold_text=%s
        WHERE organization_id=%s AND alert_id=%s AND condition='ACTIVE'""",
        (value, peak, text, tx.org, alert["alert_id"]),
    )


def _evaluate_station(tx, station_id, now, counts):
    _lock(tx, f"alert-weather:{tx.org}:{station_id}")
    active = {
        r["hazard"]: r
        for r in tx.all(
            """SELECT * FROM farm.alerts WHERE organization_id=%s AND station_id=%s AND kind='WEATHER'
            AND condition='ACTIVE' FOR UPDATE""",
            (tx.org, station_id),
        )
    }
    crops = {
        r["crop_code"]
        for r in tx.all(
            """SELECT DISTINCT p.crop_code FROM farm.field_profiles p JOIN farm.production_units u
            ON u.organization_id=p.organization_id AND u.unit_id=p.unit_id
            WHERE p.organization_id=%s AND u.station_id=%s AND u.unit_type='FIELD' AND u.status='ACTIVE'
            AND p.crop_code IS NOT NULL""",
            (tx.org, station_id),
        )
    }
    day = now.astimezone(LOCAL).date()
    lines = cold_lines(crops, day)
    found = cold_line(crops, day)
    rain = weather_observed.station_rows(tx, station_id, now, weather_observed.WINDOW, [CODES["RAIN"]])
    others = weather_observed.station_rows(
        tx, station_id, now, RECOVER_WINDOW, [CODES["WIND"], CODES["HEAT"]]
    )
    for hazard in HAZARDS:
        alert = active.get(hazard)
        if hazard == "COLD" and found is None:
            if alert is not None:
                _close(tx, alert, now, CROP_LINE_ENDED)
            continue
        if hazard == "RAIN":
            action, value, text = judge("RAIN", rain, now=now)
        elif hazard == "COLD":
            action, value, text = judge(
                "COLD", others, now=now, line=found[0], tomato=TOMATO_CROP in crops
            )
        else:
            action, value, text = judge(hazard, others, now=now)
        _apply(tx, station_id, hazard, alert, action, value, text, lines, now, counts)


def evaluate_stations(tx, now: datetime, counts: dict) -> None:
    """一轮评价本公司的基地天气预警（在 alert_engine.evaluate 的事务里，单元评价之后）。"""
    counts.setdefault("weather_opened", 0)
    counts.setdefault("weather_recovered", 0)
    counts.setdefault("escalated", 0)
    counts.setdefault("failed_units", 0)
    # 气象站配置被取消（没有配置行或测点为空）：这个基地进行中的天气预警关闭
    for alert in tx.all(
        """SELECT a.* FROM farm.alerts a
        LEFT JOIN farm.alert_weather_sources w
          ON w.organization_id=a.organization_id AND w.station_id=a.station_id
        WHERE a.organization_id=%s AND a.kind='WEATHER' AND a.condition='ACTIVE'
        AND coalesce(cardinality(w.observed_point_ids),0)=0
        ORDER BY a.station_id,a.hazard""",
        (tx.org,),
    ):
        _lock(tx, f"alert-weather:{tx.org}:{alert['station_id']}")
        _close(tx, alert, now, WEATHER_SOURCE_REMOVED)
    # 基地停用，或基地里已没有在用单元（下面的评价不再轮到这个基地）：进行中的天气预警关闭，
    # 否则会一直挂着。条件与下面挑基地的条件正好互补；塘口、地块自己的预警不动（照 alert_engine 原样保持）。
    for alert in tx.all(
        """SELECT a.* FROM farm.alerts a
        LEFT JOIN iot.stations s ON s.organization_id=a.organization_id AND s.station_id=a.station_id
        WHERE a.organization_id=%s AND a.kind='WEATHER' AND a.condition='ACTIVE'
        AND (s.status IS DISTINCT FROM 'ACTIVE'
             OR NOT EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=a.organization_id
                           AND u.station_id=a.station_id AND u.status='ACTIVE'))
        ORDER BY a.station_id,a.hazard""",
        (tx.org,),
    ):
        _lock(tx, f"alert-weather:{tx.org}:{alert['station_id']}")
        _close(tx, alert, now, STATION_INACTIVE)
    stations = tx.all(
        """SELECT w.station_id FROM farm.alert_weather_sources w
        JOIN iot.stations s ON s.organization_id=w.organization_id AND s.station_id=w.station_id
        WHERE w.organization_id=%s AND cardinality(w.observed_point_ids)>0 AND s.status='ACTIVE'
        AND EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=w.organization_id
                   AND u.station_id=w.station_id AND u.status='ACTIVE')
        ORDER BY w.station_id""",
        (tx.org,),
    )
    for row in stations:
        station_id = row["station_id"]
        local = dict.fromkeys(("weather_opened", "weather_recovered", "escalated"), 0)
        try:
            with tx.connection.transaction():
                _evaluate_station(tx, station_id, now, local)
        except Exception as error:  # 只吞单个基地可跳过的错误，其余原样抛出（同 alert_engine.evaluate）
            if isinstance(error, RETRY_ERRORS) and not isinstance(error, SKIP_ERRORS):
                raise
            if not isinstance(error, (psycopg.Error, FarmError)):
                raise
            LOGGER.warning(
                "天气预警评价跳过一个基地 organization=%s station=%s", tx.org, station_id, exc_info=True
            )
            counts["failed_units"] += 1
            continue
        for key, value in local.items():
            counts[key] += value
