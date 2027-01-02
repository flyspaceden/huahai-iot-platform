"""预警重做：预警列表、详情、认领（“我来处理”）、处理与备注。

并发规则：认领/处理先对预警行 SELECT … FOR UPDATE，再看当前状态——两个人几乎同时点“我来处理”，
后到的人在锁释放后读到“已被认领”，得到 409 ALREADY_CLAIMED（“已由某某处理”）。
版本规则：请求里的 revision 是页面上看到的版本；评价器升级严重程度或别人处理后版本会变，
旧版本的请求得到 409 VERSION_CONFLICT，需要刷新后再处理。备注只追加日志，不改版本。

排队（case_lock，事务开始之前在独立连接上取会话级 advisory lock）：
- 认领/处理/备注：公司锁（共享）+ 这条预警的锁（独占，备注不取）；评价器与通知规划：公司锁（独占）。
- 原因：Serializable 下，事务快照在第一条语句就定了，事务里再等行锁，对方一提交就是序列化冲突（40001）；
  同一条预警被多人同时点、或评价器每轮刷新读数时恰好有人点“我来处理”，3 次重试用完即 503。
  在事务开始前排队，轮到时快照已包含对方的提交，不再冲突。
- 同时消除锁顺序窗口：评价器在一个事务里先改预警 A（触发器锁住报告 R）再改预警 B，
  认领者先锁 B 再经触发器等 R，会死锁（40P01）。两者现在互斥，不会再交叉持锁。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from . import alert_settings, device_board, probe_history
from .models import MEASURE_LABELS
from .record_lists import LOCAL_DAY
from .repository import FarmError, day_range, digest, fail

log = logging.getLogger(__name__)

READ = "iot.alerts.read"
HANDLE = "iot.alerts.handle"  # 认领、处理、备注
STATUSES = ("active", "handling", "ended")
KINDS = ("WATER", "DEVICE", "WEATHER")
SERIES_WINDOW = timedelta(hours=2)
SERIES_BUCKETS = 24
DEVICE_NAME = "设备离线"

SUGGESTIONS = {
    41206: "开增氧机，暂停投喂，30 分钟后复看读数",
    41201: "加注新水或遮阴，减少投喂",
    41202: "少量换水，检查水色和藻相",
    41207: "换水并减少投喂，必要时用水质改良剂",
    41208: "换水并减少投喂，必要时用水质改良剂",
    # 地块土壤（四期）
    41302: "检查灌溉，土壤偏干及时补水，过湿注意排水",
    41304: "复测土壤酸碱度，必要时调节",
}
DEVICE_SUGGESTION = "检查网关供电和网络，必要时报修"
# 基地天气预警（四期 C2）：按灾害给建议，不出现“设备”字样
WEATHER_SUGGESTIONS = {
    # 暴雨的“塘埂 / 田埂”按基地里有什么定（见 _ridge）
    "RAIN": "疏通沟渠及时排水，检查{ridge}",
    "WIND": "加固棚架、支架和覆盖物，暂停高处作业",
    "HEAT": "遮阳降温，早晚补水，避开正午作业",
    "COLD": "覆盖保温或熏烟防寒，关注夜间最低气温",
}
# 关闭原因（farm.alerts.closed_reason）的中文
CLOSE_REASONS = {
    "RULE_CHANGED": "因修改提醒设置关闭",
    "DEVICE_RETIRED": "盒子已拆回或报废",
    "DEVICE_MOVED": "盒子已换到别的塘或地块",
    "PROBE_REMOVED": "探头已取下",
    "CROP_LINE_ENDED": "作物低温线已不适用",
    "WEATHER_SOURCE_REMOVED": "基地气象站已取消",
    "STATION_INACTIVE": "基地已停用",
}
# 发送前取消（alert_delivery 写入 reason_code + 中文 reason）：不是“没有可用通知方式”。按 reason_code 判断，改文案不影响。
CANCELLED = {
    "ALERT_ENDED": "预警已结束",
    "ALREADY_CLAIMED": "已有人处理",
    "NO_ACCESS": "已无权查看这口塘",
    "INACTIVE": "账号已停用",
}
MOOT_CODES = frozenset(CANCELLED)
# NO_ACCESS 按预警挂在哪里给文字（塘口照旧“这口塘”）
NO_ACCESS_TEXT = {"FIELD": "已无权查看这块地", "WEATHER": "已无权查看这个基地"}


def cancel_reason(code, alert):
    """发送前取消的中文原因：NO_ACCESS 按塘口 / 地块 / 基地天气给文字，其余照 CANCELLED。"""
    if code == "NO_ACCESS" and alert is not None:
        key = "WEATHER" if alert.get("kind") == "WEATHER" else alert.get("unit_type")
        return NO_ACCESS_TEXT.get(key, CANCELLED[code])
    return CANCELLED[code]


DEFAULT_SUGGESTION = "现场核实后处理"

STATUS_SQL = {
    "active": "a.condition='ACTIVE' AND a.handling='NONE'",
    "handling": "a.condition='ACTIVE' AND a.handling<>'NONE'",
    "ended": "a.condition IN ('RECOVERED','CLOSED')",
}
SEVERITY_RANK = "(CASE a.severity WHEN 'CRITICAL' THEN 0 ELSE 1 END)"

_FROM = """FROM farm.alerts a
 LEFT JOIN farm.production_units u ON u.organization_id=a.organization_id AND u.unit_id=a.unit_id
 LEFT JOIN iot.stations st ON st.organization_id=a.organization_id
   AND st.station_id=coalesce(a.station_id,u.station_id)
 LEFT JOIN farm.business_users cb ON cb.user_id=a.claimed_by
 LEFT JOIN farm.business_users hb ON hb.user_id=a.handled_by"""
_COLUMNS = """a.*, u.name AS unit_name, u.code AS unit_code, u.unit_type, st.name AS station_name,
 st.station_id AS base_station_id,
 cb.display_name AS claimed_by_name, hb.display_name AS handled_by_name,
 CASE WHEN a.condition='CLOSED' THEN (SELECT max(l.at) FROM farm.alert_logs l
   WHERE l.organization_id=a.organization_id AND l.alert_id=a.alert_id
     AND l.kind IN ('CLOSED','RULE_CHANGED'))
 END AS closed_at"""


CASE_LOCK_TIMEOUT = "10s"
CASE_BUSY = "预警正在更新，请稍后重试"


@contextmanager
def case_lock(connect_factory, organization_id, alert_id=None, *, exclusive=False):
    """事务开始前排队（见模块说明）。没有连接工厂（单元测试替身）时不排队。
    exclusive=True：评价器 / 通知规划，独占本公司；否则共享本公司，并独占 alert_id（给了的话）。
    等待超过 10 秒返回 503（可用原命令重试）。会话结束（关连接）即释放。"""
    if connect_factory is None:
        yield
        return
    connection = connect_factory()
    try:
        connection.autocommit = True
        connection.execute("SELECT set_config('lock_timeout',%s,false)", (CASE_LOCK_TIMEOUT,))
        company = f"alert-cases:{organization_id}"
        try:
            if exclusive:
                connection.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", (company,))
            else:
                connection.execute("SELECT pg_advisory_lock_shared(hashtextextended(%s,0))", (company,))
                if alert_id is not None:
                    connection.execute(
                        "SELECT pg_advisory_lock(hashtextextended(%s,0))",
                        (f"alert-case:{organization_id}:{alert_id}",),
                    )
        except psycopg.errors.LockNotAvailable:
            fail("RETRYABLE_UNAVAILABLE", CASE_BUSY, 503)
        yield
    finally:
        connection.close()


def _ridge(unit_types):
    """暴雨建议里检查什么：只有地块“棚架和田埂”，塘口和地块都有“棚架、塘埂和田埂”，
    其余（只有塘口 / 查不到）照旧“棚架和塘埂”。"""
    kinds = set(unit_types or ())
    if "FIELD" in kinds:
        return "棚架、塘埂和田埂" if "POND" in kinds else "棚架和田埂"
    return "棚架和塘埂"


def suggestion(kind, metric_code, hazard=None, unit_types=None):
    """处置建议。天气预警的 unit_types 是预警所在基地在用单元的类型（POND / FIELD）。"""
    if kind == "DEVICE":
        return DEVICE_SUGGESTION
    if kind == "WEATHER":
        return WEATHER_SUGGESTIONS.get(hazard or "", DEFAULT_SUGGESTION).format(ridge=_ridge(unit_types))
    return SUGGESTIONS.get(metric_code, DEFAULT_SUGGESTION)


def _base_unit_types(tx, row):
    """天气预警所在基地在用单元有哪些类型（暴雨建议据此写塘埂 / 田埂）。"""
    if row["kind"] != "WEATHER" or not row.get("station_id"):
        return ()
    found = tx.all(
        "SELECT DISTINCT unit_type FROM farm.production_units "
        "WHERE organization_id=%s AND station_id=%s AND status='ACTIVE'",
        (tx.org, row["station_id"]),
    )
    return tuple(r["unit_type"] for r in found)


def display_state(row):
    if row["condition"] == "CLOSED":
        return "CLOSED"
    if row["condition"] == "RECOVERED":
        return "RECOVERED" if row["handling"] != "NONE" else "AUTO_RECOVERED"
    return {"NONE": "OPEN", "CLAIMED": "CLAIMED", "HANDLED": "HANDLED"}[row["handling"]]


def _visible(tx):
    """能看到这条预警的范围：有塘的按塘范围；没有塘的只给全公司范围的人。

    基地天气预警（四期，不挂单元）：能看这个基地里任意一个在用单元的人都能看；全公司范围的人照旧都能看。
    """
    scope, params = tx.scope_sql("unit", "u")
    base_scope, base_params = tx.scope_sql("unit", "wu")
    everywhere = str(
        getattr(tx, "iam_stations", None) is None
        and (tx.is_company_permission_owner() or tx.membership()["scope_mode"] == "ALL_COMPANY")
    ).upper()
    # 保险查看替身：只按塘口和地块算（棚舍等没有“预警”这一类）；公司成员照旧按任一在用单元
    kinds = " AND wu.unit_type IN ('POND','FIELD')" if getattr(tx, "insurer_units", None) is not None else ""
    weather = (
        "(a.kind='WEATHER' AND (" + everywhere + " OR EXISTS(SELECT 1 FROM farm.production_units wu"
        " WHERE wu.organization_id=a.organization_id AND wu.station_id=a.station_id AND wu.status='ACTIVE'"
        f"{kinds} AND ({base_scope}))))"
    )
    return (
        f"((u.unit_id IS NOT NULL AND ({scope}))"
        f" OR (a.unit_id IS NULL AND a.kind<>'WEATHER' AND {everywhere}) OR {weather})",
        [*params, *base_params],
    )


def _load(tx, alert_id, *, lock=False):
    visible, params = _visible(tx)
    row = tx.one(
        f"SELECT {_COLUMNS} {_FROM} WHERE a.organization_id=%s AND a.alert_id=%s AND {visible}"
        + (" FOR UPDATE OF a" if lock else ""),
        [tx.org, alert_id, *params],
    )
    if not row:
        fail()
    return row


def _same(user_id, mine):
    return mine is not None and user_id is not None and str(user_id) == mine


def _title(row):
    from .alert_view import type_label  # alert_view 引用本模块，这里延迟导入

    return type_label(row["kind"], row.get("unit_type"), row.get("hazard"))


def _view(row, metrics, now, actor=None):
    meta = metrics.get(row["metric_code"], {})
    mine = str(actor) if actor is not None else None
    measured = row["kind"] in ("WATER", "WEATHER")  # 天气预警也有指标名和单位，不显示成“设备离线”
    end = row["recovered_at"] or row.get("closed_at") or (now if row["condition"] == "ACTIVE" else None)
    return {
        "alert_id": row["alert_id"],
        "unit_id": row["unit_id"],
        "unit_name": row["unit_name"],
        "unit_code": row["unit_code"],
        "station_name": row["station_name"],
        # 所在基地（天气预警取自身，单元预警取单元的基地）：小程序据此挑本基地单元给天气预警挂现场照片
        "station_id": row.get("base_station_id") or row.get("station_id"),
        "kind": row["kind"],
        # 四期：POND / FIELD / null（基地天气预警不挂单元）；RAIN / WIND / HEAT / COLD / null
        "unit_type": row.get("unit_type"),
        "hazard": row.get("hazard"),
        "metric_code": row["metric_code"],
        # 标题（列表、详情、提醒、报告共用）：水质预警 / 土壤预警 / 暴雨·大风·高温·低温预警 / 设备离线
        "title": _title(row),
        "metric_name": (meta.get("name") or str(row["metric_code"])) if measured else DEVICE_NAME,
        "unit": meta.get("unit") if measured else None,
        "severity": row["severity"],
        "condition": row["condition"],
        "handling": row["handling"],
        "display_state": display_state(row),
        "last_value": alert_settings._num(row["last_value"]),
        "peak_value": alert_settings._num(row["peak_value"]),
        "threshold_text": row["threshold_text"],
        "opened_at": row["opened_at"],
        "recovered_at": row["recovered_at"],
        "closed_reason_text": CLOSE_REASONS.get(row.get("closed_reason") or "")
        if row["condition"] == "CLOSED"
        else None,
        "duration_minutes": max(0, int((end - row["opened_at"]).total_seconds() // 60)) if end else None,
        "claimed_by_name": row["claimed_by_name"],
        "claimed_at": row["claimed_at"],
        "handled_by_name": row["handled_by_name"],
        "handled_at": row["handled_at"],
        # 页面据此区分“我在处理”和“别人在处理”（同名的人也能分清）
        "claimed_by_me": _same(row["claimed_by"], mine),
        "handled_by_me": _same(row["handled_by"], mine),
        "revision": row["revision"],
    }


# ---------------------------------------------------------------- 列表


# 游标签名（M10）：密钥由 runtime 从已配置的服务器密钥（数据库口令）按用途单独派生，重启、多进程都一致，
# 不新增配置（经 API 注入为 tx.alert_cursor_key）；没有注入时（测试 / 本机直接调用）用本进程随机密钥。
# HMAC 输入另加用途前缀，与其他分页签名域分离。
_PROCESS_CURSOR_KEY = secrets.token_bytes(32)
_CURSOR_DOMAIN = b"alerts-cursor-v1:"


def _cursor_key(tx):
    return getattr(tx, "alert_cursor_key", None) or _PROCESS_CURSOR_KEY


def _sign(tx, encoded):
    return hmac.new(_cursor_key(tx), _CURSOR_DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()


def _cursor_binding(tx, status, unit_id, kind):
    """游标只对同一人、同一公司、同一筛选有效；换了筛选或换了人一律失效。"""
    return digest({"actor": tx.actor, "org": tx.org, "status": status, "unit_id": unit_id, "kind": kind})


def _encode_cursor(tx, row, binding):
    rank = 0 if row["severity"] == "CRITICAL" else 1
    raw = json.dumps(
        [rank, row["opened_at"].isoformat(), str(row["alert_id"]), binding], separators=(",", ":")
    )
    encoded = base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")
    return encoded + "." + _sign(tx, encoded)


def _decode_cursor(tx, cursor, binding):
    try:
        encoded, signature = cursor.split(".")
        expected = _sign(tx, encoded)
        if not hmac.compare_digest(expected, signature):
            raise ValueError()
        rank, opened_at, alert_id, bound = json.loads(
            base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        )
        if rank not in (0, 1) or bound != binding:
            raise ValueError()
        return rank, datetime.fromisoformat(opened_at), str(UUID(alert_id))
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        fail("CURSOR_INVALID", "游标已失效，请重新读取", 409)


# 什么时候结束的：恢复时间；按规则关闭、没有恢复过的用关闭那一刻
_ENDED_AT = """coalesce(a.recovered_at,(SELECT max(el.at) FROM farm.alert_logs el
 WHERE el.organization_id=a.organization_id AND el.alert_id=a.alert_id AND el.kind IN ('CLOSED','RULE_CHANGED')))"""
# 按页码取时能换的排序；同值按编号，翻页不重不漏
SORTS = {
    "severity": f"{SEVERITY_RANK}, a.opened_at DESC, a.alert_id DESC",
    "-opened_at": "a.opened_at DESC, a.alert_id DESC",
    "opened_at": "a.opened_at, a.alert_id",
    "-ended_at": f"{_ENDED_AT} DESC NULLS LAST, a.alert_id DESC",
    "ended_at": f"{_ENDED_AT} NULLS LAST, a.alert_id",
}


def list_alerts(tx, *, status="active", unit_id=None, kind=None, limit=50, cursor=None, offset=None, sort=None,
                severity=None, station_id=None, date_from=None, date_to=None):
    """offset 给了就按页码取：附总数 total，可换排序；不给照旧按游标，严重的在前。
    日期按预警开始的那天（北京时间）算；级别和日期只筛列表，不影响上面三个数。"""
    tx.require(READ)
    if status not in STATUSES:
        fail("VALIDATION_FAILED", "预警状态无效", 422)
    # kind：一种（字符串）或几种（元组，如保险侧的水质 + 天气）
    kinds = (kind,) if isinstance(kind, str) else tuple(kind) if kind is not None else None
    if kinds is not None and (not kinds or any(k not in KINDS for k in kinds)):
        fail("VALIDATION_FAILED", "预警类型无效", 422)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        fail("VALIDATION_FAILED", "分页大小必须在1至200之间", 422)
    unit = tx.resource("unit", unit_id) if unit_id is not None else None
    visible, params = _visible(tx)
    where, args = ["a.organization_id=%s", visible], [tx.org, *params]
    if unit is not None:
        # 按单元筛：同时列出这个单元所在基地的天气预警
        where.append("(a.unit_id=%s OR (a.kind='WEATHER' AND a.station_id=%s))")
        args += [unit_id, unit["station_id"]]
    if kinds is not None:
        where.append("a.kind=ANY(%s::text[])")
        args.append(list(kinds))
    if station_id is not None:
        tx.resource("station", station_id)
        where.append("st.station_id=%s")
        args.append(station_id)
    if (sort or "severity") not in SORTS or (sort and offset is None) or (offset is not None and cursor):
        fail("VALIDATION_FAILED", "排序方式或页码无效", 422)
    counts = tx.one(
        f"""SELECT count(*) FILTER (WHERE a.condition='ACTIVE' AND a.handling='NONE')::int AS active,
 count(*) FILTER (WHERE a.condition='ACTIVE' AND a.handling<>'NONE')::int AS handling,
 count(*) FILTER (WHERE a.condition='RECOVERED' AND a.recovered_at IS NOT NULL
   AND (a.recovered_at AT TIME ZONE 'Asia/Shanghai')::date=(now() AT TIME ZONE 'Asia/Shanghai')::date)::int
   AS recovered_today
 {_FROM} WHERE {" AND ".join(where)}""",
        args,
    )
    where.append(STATUS_SQL[status])
    for sql, value in (("(a.severity='CRITICAL')=%s", None if severity is None else severity == "CRITICAL"),
                       *day_range(LOCAL_DAY.format("a.opened_at"), date_from, date_to)):
        if value is not None:
            where.append(sql)
            args.append(value)
    metrics, now = alert_settings._metric_lookup(), datetime.now(UTC)
    shown = {key: counts[key] for key in ("active", "handling", "recovered_today")}
    if offset is not None:
        source = f"{_FROM} WHERE {' AND '.join(where)}"
        total = tx.one(f"SELECT count(*) AS n {source}", args)["n"]
        rows = tx.all(f"SELECT {_COLUMNS} {source} ORDER BY {SORTS[sort or 'severity']} LIMIT %s OFFSET %s",
                      [*args, limit, offset])
        return {"items": [_view(r, metrics, now, tx.actor) for r in rows], "counts": shown, "next_cursor": None,
                "total": total}
    binding = _cursor_binding(
        tx, status, str(unit_id) if unit_id is not None else None, kind if isinstance(kind, str) else kinds
    )
    if cursor:
        rank, opened_at, alert_id = _decode_cursor(tx, cursor, binding)
        where.append(
            f"({SEVERITY_RANK}>%s OR ({SEVERITY_RANK}=%s AND (a.opened_at<%s::timestamptz"
            " OR (a.opened_at=%s::timestamptz AND a.alert_id<%s::uuid))))"
        )
        args += [rank, rank, opened_at, opened_at, alert_id]
    rows = tx.all(
        f"SELECT {_COLUMNS} {_FROM} WHERE {' AND '.join(where)}"
        f" ORDER BY {SEVERITY_RANK}, a.opened_at DESC, a.alert_id DESC LIMIT %s",
        [*args, limit + 1],
    )
    next_cursor = _encode_cursor(tx, rows[limit - 1], binding) if len(rows) > limit else None
    return {
        "items": [_view(r, metrics, now, tx.actor) for r in rows[:limit]],
        "counts": shown,
        "next_cursor": next_cursor,
    }


# ---------------------------------------------------------------- 详情


def _telemetry_rows(tx, unit_id, metric_code, since_ms, until_ms):
    """近两小时读数，用现有的读数函数（与旧塘口趋势同源）；出错时返回空，详情页照常打开。"""
    window = (unit_id, metric_code, since_ms, until_ms)
    try:
        with tx.connection.transaction():
            try:
                with tx.connection.transaction():
                    return (
                        tx.one(
                            "SELECT farm.iot_unit_telemetry(%s,%s,%s,%s,false,NULL::uuid,NULL::text,%s) AS rows",
                            (*window, SERIES_BUCKETS),
                        )["rows"]
                        or []
                    )
            except psycopg.errors.RaiseException as error:
                if not probe_history.is_identity_conflict(error):
                    raise
                return probe_history.only_probe_rows(tx, *window, SERIES_BUCKETS)
    except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
        raise
    except psycopg.Error as error:
        log.warning("alert detail: telemetry query failed (%s)", type(error).__name__)
        return []


def _series(tx, row, now):
    if row["kind"] != "WATER" or row["metric_code"] is None or row["unit_id"] is None:
        return []
    if "iot.telemetry.read" not in tx.permissions():
        return []
    until = row["recovered_at"] or row.get("closed_at") or now
    since = until - SERIES_WINDOW
    rows = _telemetry_rows(
        tx, row["unit_id"], row["metric_code"], int(since.timestamp() * 1000), int(until.timestamp() * 1000)
    )
    points = []
    for reading in rows if isinstance(rows, list) else []:
        original = reading.get("original") if isinstance(reading.get("original"), dict) else {}
        if reading.get("metric_code") != row["metric_code"]:
            continue
        # 质量与来源在 original 里（与旧塘口趋势读取一致）；只画设备来源、质量合格的点。
        source = original.get("source_type", reading.get("source_type"))
        quality = original.get("quality", reading.get("quality"))
        if source not in (None, "DEVICE") or quality not in (None, "GOOD"):
            continue
        value = original.get("value_text", reading.get("value_text", reading.get("value")))
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError):
            continue
        if reading.get("observed_at"):
            points.append({"t": str(reading["observed_at"]), "v": alert_settings._num(number)})
    return sorted(points, key=lambda p: p["t"])


def _detail(tx, row):
    now = datetime.now(UTC)
    metrics = alert_settings._metric_lookup()
    key = (tx.org, row["alert_id"])
    logs = tx.all(
        """SELECT l.log_id,l.at,l.kind,b.display_name AS actor_name,l.measures,l.note,l.photo_ids,l.payload
 FROM farm.alert_logs l LEFT JOIN farm.business_users b ON b.user_id=l.actor_id
 WHERE l.organization_id=%s AND l.alert_id=%s ORDER BY l.at,l.log_id""",
        key,
    )
    deliveries = tx.all(
        """SELECT d.user_id,b.display_name AS user_name,d.channel,d.purpose,d.status,d.reason,d.reason_code,
 d.updated_at AS at
 FROM farm.alert_deliveries d LEFT JOIN farm.business_users b ON b.user_id=d.user_id
 WHERE d.organization_id=%s AND d.alert_id=%s ORDER BY d.created_at,d.delivery_id""",
        key,
    )
    # 一个人所有通知都没发出去（全部跳过/失败）= 没有可用通知方式，页面必须醒目提示。
    # 因预警已结束/已有人处理/此人已无权限而取消的发送不是“通道不可用”，不参与判断。
    reachable = {d["user_id"] for d in deliveries if d["status"] in {"PENDING", "SENDING", "SENT"}}
    no_channel = []
    for d in deliveries:
        if d["status"] == "SKIPPED" and d["reason_code"] in MOOT_CODES:
            continue
        if d["user_id"] not in reachable and (d["user_name"] or "") not in no_channel:
            no_channel.append(d["user_name"] or "")
    return {
        **_view(row, metrics, now, tx.actor),
        "logs": [
            {
                "log_id": entry["log_id"],
                "at": entry["at"],
                "kind": entry["kind"],
                "actor_name": entry["actor_name"],
                "measures": entry["measures"] or [],
                "note": entry["note"],
                "photo_ids": entry["photo_ids"] or [],
                "payload": entry["payload"],
            }
            for entry in logs
        ],
        "deliveries": [
            {k: d[k] for k in ("user_id", "user_name", "channel", "purpose", "status", "reason", "at")}
            for d in deliveries
        ],
        "no_channel_users": no_channel,
        "series": _series(tx, row, now),
        "suggestion": suggestion(row["kind"], row["metric_code"], row.get("hazard"), _base_unit_types(tx, row)),
    }


def alert_detail(tx, alert_id):
    tx.require(READ)
    return _detail(tx, _load(tx, alert_id))


# ---------------------------------------------------------------- 认领 / 处理 / 备注


def _log(tx, alert_id, kind, *, measures=None, note=None, photo_ids=None, payload=None):
    tx.insert(
        "alert_logs",
        {
            "organization_id": tx.org,
            "alert_id": alert_id,
            "kind": kind,
            "actor_id": tx.actor,
            "measures": measures or None,
            "note": note,
            "photo_ids": photo_ids or None,
            "payload": Jsonb(payload) if payload is not None else None,
            "planned_at": None,
        },
    )


def _ensure_open(row):
    if row["condition"] != "ACTIVE":
        fail(
            "ALERT_ENDED",
            "这条预警已经结束，不需要再处理" if row["condition"] == "RECOVERED" else "这条预警已经关闭",
            409,
        )


def _ensure_revision(row, revision):
    if row["revision"] != revision:
        fail("VERSION_CONFLICT", "这条预警刚有新变化，已为你刷新", 409)


def _taken(row):
    return FarmError("ALREADY_CLAIMED", f"已由{row['claimed_by_name'] or '其他人'}处理", 409)


def _advance(tx, row, revision, changes):
    """版本比较并交换：行已被本事务锁住，这里是第二道保险。"""
    sets = ",".join(f"{k}=%s" for k in changes)
    updated = tx.one(
        f"UPDATE farm.alerts SET {sets},revision=revision+1"
        " WHERE organization_id=%s AND alert_id=%s AND revision=%s"
        " RETURNING alert_id",
        (*changes.values(), tx.org, row["alert_id"], revision),
    )
    if not updated:
        fail("VERSION_CONFLICT", "这条预警刚有新变化，已为你刷新", 409)


def _fresh(tx, alert_id):
    return _detail(tx, _load(tx, alert_id))


def claim(tx, alert_id, body):
    def apply():
        tx.require(READ)
        tx.require(HANDLE)
        row = _load(tx, alert_id, lock=True)
        _ensure_open(row)
        if row["handling"] != "NONE":
            if str(row["claimed_by"]) == str(tx.actor):
                return _fresh(tx, alert_id)  # 自己已认领：重复点击不报错
            raise _taken(row)
        _ensure_revision(row, body.revision)
        _advance(
            tx, row, body.revision, {"handling": "CLAIMED", "claimed_by": tx.actor, "claimed_at": _now(tx)}
        )
        _log(tx, alert_id, "CLAIMED")
        return _fresh(tx, alert_id)

    return tx.command(f"alert-claim:{alert_id}", body, apply)


def _now(tx):
    return tx.one("SELECT clock_timestamp() AS now")["now"]


def _photos(tx, photo_ids, unit_id):
    return device_board.photos_for_unit(tx, photo_ids, unit_id, "这条预警的处理凭证")


def _base_photos(tx, photo_ids, station_id):
    """天气预警（不挂单元）的处理凭证：照片必须归到这个基地里的单元（同公司；没归单元的不收）。"""
    seen = list(dict.fromkeys(str(p) for p in photo_ids))
    for photo_id in seen:
        try:
            photo = tx.photo(photo_id)
        except FarmError as error:
            if error.status in {403, 404}:
                fail("PHOTO_INVALID", "照片不存在或当前账号不能查看", 422)
            raise
        photo_unit = photo.get("unit_id")
        if photo_unit is None:
            fail("PHOTO_INVALID", "照片没有归到这个基地的塘或地块，不能作为这条预警的处理凭证", 422)
        same = tx.one(
            "SELECT 1 AS x FROM farm.production_units"
            " WHERE organization_id=%s AND unit_id=%s AND station_id=%s",
            (tx.org, photo_unit, station_id),
        )
        if not same:
            fail("PHOTO_INVALID", "照片属于其他基地，不能作为这条预警的处理凭证", 422)
        if photo.get("operation") == "VOID":
            fail("PHOTO_INVALID", "照片已作废，不能作为这条预警的处理凭证", 422)
    return seen


# 设备离线预警不能选水质措施（开增氧机、换水等）
DEVICE_MEASURES = frozenset({"DEVICE_REPAIR", "FALSE_ALARM", "OTHER"})
# 四期“数据约定 C3”：地块土壤预警、基地天气预警各自能选的措施（塘口水质预警不校验，和原来一样）
SOIL_MEASURES = frozenset({"IRRIGATE", "DRAIN", "ADJUST_PH", "DEVICE_REPAIR", "FALSE_ALARM", "OTHER"})
WEATHER_MEASURES = frozenset({"DRAIN", "REINFORCE", "COLD_PROTECT", "HEAT_PROTECT", "FALSE_ALARM", "OTHER"})


def _check_measures(row, measures):
    """按预警种类校验措施：地块土壤只能选 SOIL_MEASURES，天气只能选 WEATHER_MEASURES（不符 422）。"""
    if row["kind"] == "WEATHER":
        allowed, name = WEATHER_MEASURES, "天气预警"
    elif row["kind"] == "WATER" and row.get("unit_type") == "FIELD":
        allowed, name = SOIL_MEASURES, "土壤预警"
    else:
        return
    if not set(measures) <= allowed:
        names = "、".join(MEASURE_LABELS[code] for code in sorted(allowed, key=list(MEASURE_LABELS).index))
        fail("VALIDATION_FAILED", f"{name}只能选择：{names}", 422)


NO_WORK_ORDER = {"created": False, "reason": "无权限创建报修单，请联系设备负责人"}
# 报修失败的原因按真实情况说：设备不存在、已解绑（含本人看不到），不能一律说“无权限”。
WORK_ORDER_SKIPPED = {
    "DEVICE_NOT_FOUND": "设备不存在或已解绑，未生成报修单",
}


def _repair_order(tx, row, measures, note):
    """设备预警处理时同时报修，与处理在同一事务；没有报修权限时跳过（处理本身照常成功）。"""
    if row["kind"] != "DEVICE" or row["gateway_id"] is None or "DEVICE_REPAIR" not in measures:
        fail("VALIDATION_FAILED", "只有选择“设备检修”的设备预警才能同时生成报修工单", 422)
    permissions = tx.permissions()
    viewers = {device_board.COMPANY_VIEW, device_board.POND_VIEW}
    if device_board.REPORT not in permissions or not viewers & permissions:
        return dict(NO_WORK_ORDER)
    existing = tx.one(
        """SELECT order_id FROM farm.device_work_orders
 WHERE organization_id=%s AND device_id=%s AND status<>'DONE'
 ORDER BY created_at DESC LIMIT 1""",
        (tx.org, row["gateway_id"]),
    )
    if existing:
        return {"created": False, "reused": True, "work_order_id": str(existing["order_id"])}
    name = row["unit_name"] or "设备"
    try:
        order = device_board.create_order_row(
            tx, "GATEWAY", row["gateway_id"], f"预警报修：{name}设备离线"[:100], note
        )
    except FarmError as error:
        if error.code in WORK_ORDER_SKIPPED:
            return {"created": False, "reason": WORK_ORDER_SKIPPED[error.code]}
        if error.status in {403, 404}:
            return dict(NO_WORK_ORDER)
        raise
    return {"created": True, "work_order_id": str(order["order_id"])}


def _name(tx, user_id):
    found = tx.one("SELECT display_name FROM farm.business_users WHERE user_id=%s", (user_id,))
    return (found or {}).get("display_name") or "其他人"


def handle(tx, alert_id, body):
    def apply():
        tx.require(READ)
        tx.require(HANDLE)
        row = _load(tx, alert_id, lock=True)
        _ensure_open(row)
        mine = str(tx.actor)
        if row["revision"] != body.revision:
            # 刚被别人处理/接手：告诉用户是谁；评价器升级等其他变化只提示刷新。
            who = row["handled_by_name"] or row["claimed_by_name"]
            if (
                row["handling"] != "NONE"
                and who
                and mine not in {str(row["claimed_by"]), str(row["handled_by"])}
            ):
                fail("ALREADY_CLAIMED", f"已由{who}处理，请刷新后再看", 409)
            _ensure_revision(row, body.revision)
        measures = list(dict.fromkeys(body.measures))
        if row["kind"] == "DEVICE" and not set(measures) <= DEVICE_MEASURES:
            fail("MEASURE_NOT_ALLOWED", "设备离线预警只能选择“设备检修”“误报”或“其他”", 422)
        _check_measures(row, measures)
        note = (body.note or "").strip() or None
        if row["kind"] == "WEATHER":
            photos = _base_photos(tx, body.photo_ids, row["station_id"])
        else:
            photos = _photos(tx, body.photo_ids, row["unit_id"])
        order = _repair_order(tx, row, measures, note) if body.create_work_order else None
        payload = {k: v for k, v in (order or {}).items() if k == "work_order_id"} or None
        if payload and order.get("reused"):
            payload["work_order_reused"] = True
        now = _now(tx)
        changes = {"handling": "HANDLED", "handled_by": tx.actor, "handled_at": now}
        if row["handling"] == "NONE":
            changes.update(claimed_by=tx.actor, claimed_at=now)
            _log(tx, alert_id, "CLAIMED", payload={"auto": True})
        elif str(row["claimed_by"]) != mine:
            # 夜班等情况下原认领人联系不上：允许别人接手，并留下记录。
            changes.update(claimed_by=tx.actor, claimed_at=now)
            _log(
                tx,
                alert_id,
                "CLAIMED",
                note=f"改由{_name(tx, tx.actor)}处理",
                payload={"takeover": True, "from": str(row["claimed_by"]) if row["claimed_by"] else None},
            )
        _advance(tx, row, body.revision, changes)
        _log(tx, alert_id, "HANDLED", measures=measures, note=note, photo_ids=photos, payload=payload)
        result = _fresh(tx, alert_id)
        if order is not None:
            result["work_order"] = order
        return result

    return tx.command(f"alert-handle:{alert_id}", body, apply)


def add_note(tx, alert_id, body):
    def apply():
        tx.require(READ)
        tx.require(HANDLE)
        # 备注只追加日志、不改预警行：不锁预警行（原先 FOR UPDATE 会与评价器每轮刷新读数争同一行）。
        _load(tx, alert_id)
        _log(tx, alert_id, "NOTE", note=body.note)
        return _fresh(tx, alert_id)

    return tx.command(f"alert-note:{alert_id}", body, apply)
