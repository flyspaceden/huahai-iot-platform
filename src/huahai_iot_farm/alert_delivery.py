"""预警通知：规划（谁、哪个通道、为什么）与分发（逐条发送、重试、写回结果）。

规划（spec §5.5）：
| 时机 | 预警级 | 严重级 |
| 开始 OPENED | 小程序+服务号 | 小程序+服务号+短信 |
| 升级 ESCALATED | — | 小程序+服务号+短信（接收人 + 认领人） |
| 无人认领提醒 REMIND | 不重复 | 每 30 分钟一次，最多 3 次（小程序+服务号；短信同一预警同一人至多 1 条） |
| 升级到管理者 MANAGER | — | 开始 30 分钟仍无人认领 → 公司负责人（同通道，已是接收人的不重复） |
| 恢复 RECOVERED | 认领人（小程序+服务号） | 同左 |
接收人按规划时预警当前的塘（设备预警可能已改挂）用 alert_settings.resolve_recipients 解析。
每人每通道一行；通道未配置/不可用直接记 SKIPPED + 原因。其余日志（NOTE、RULE_CHANGED、CLAIMED…）只标记已规划。

分发：每条发送持会话级 advisory lock（不占业务事务）；在收件人自己的事务里核验权限并占用额度 → 事务外发送 →
在收件人事务里写回。可重试错误隔 60 秒最多共 3 次；结果不明不重发。发出写 NOTIFIED、最终失败写 NOTIFY_FAILED。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from psycopg.types.json import Jsonb

from . import alert_cases, alert_settings
from .alert_cases import CLAIMED_REASON, ENDED_REASON, INACTIVE_REASON, NO_ACCESS_REASON
from .alert_channels import (
    CHANNELS,
    LABELS,
    LOCAL_ZONE,
    NOT_CONFIGURED,
    UNKNOWN_RESULT,
    ChannelError,
    ChannelUnavailable,
)
from .repository import FarmError, fail

log = logging.getLogger(__name__)

READ = "iot.alerts.read"
REMIND_EVERY = timedelta(minutes=30)
REMIND_MAX = 3
MANAGER_AFTER = timedelta(minutes=30)
RETRY_AFTER = timedelta(seconds=60)
MAX_ATTEMPTS = 3
PLAN_BATCH = 500
SCAN_BATCH = 200
WARN_CHANNELS = ("MINIAPP", "WECHAT_OA")
CRIT_CHANNELS = ("MINIAPP", "WECHAT_OA", "SMS")
TIMED_PURPOSES = frozenset({"OPEN", "ESCALATE", "REMIND", "MANAGER"})
TEST_COOLDOWN_SECONDS = 30
TEST_DAILY_LIMIT = 20


# ---------------------------------------------------------------- 规划


def _alert_rows(tx, alert_ids):
    if not alert_ids:
        return {}
    rows = tx.all(
        f"SELECT {alert_cases._COLUMNS} {alert_cases._FROM}"
        " WHERE a.organization_id=%s AND a.alert_id=ANY(%s::uuid[])",
        (tx.org, list(alert_ids)),
    )
    return {str(r["alert_id"]): r for r in rows}


def _recipients(tx, alert):
    if alert["unit_id"] is None:
        return list(dict.fromkeys(alert_settings._managers(tx)))
    return list(alert_settings.resolve_recipients(tx, alert["unit_id"]))


def _managers(tx, alert):
    if alert["unit_id"] is None:
        return list(dict.fromkeys(alert_settings._managers(tx)))
    return alert_settings._fallback_managers(tx, alert["unit_id"])


def _had_sms(tx, alert_id, user_id):
    return tx.one(
        "SELECT 1 AS x FROM farm.alert_deliveries WHERE organization_id=%s AND alert_id=%s AND user_id=%s "
        "AND channel='SMS' AND status IN ('PENDING','SENDING','SENT') LIMIT 1",
        (tx.org, alert_id, user_id),
    )


def _add(tx, alert, people, names, purpose, seq, now, channels):
    """每人每通道一行；返回新写入的行数。"""
    created = 0
    for user_id in dict.fromkeys(str(p) for p in people):
        for name in names:
            # 同一预警同一人短信至多 1 条，升级为严重除外。
            if name == "SMS" and purpose != "ESCALATE" and _had_sms(tx, alert["alert_id"], user_id):
                continue
            channel = channels.get(name)
            if channel is None:
                ok, reason = False, NOT_CONFIGURED[name]
            else:
                ok, reason = channel.available(tx, user_id, now=now)
            row = tx.one(
                """INSERT INTO farm.alert_deliveries(organization_id,alert_id,user_id,channel,purpose,seq,
 status,reason,created_at,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
 ON CONFLICT (alert_id,user_id,channel,purpose,seq) DO NOTHING RETURNING delivery_id""",
                (
                    tx.org,
                    alert["alert_id"],
                    user_id,
                    name,
                    purpose,
                    seq,
                    "PENDING" if ok else "SKIPPED",
                    None if ok else reason,
                    now,
                    now,
                ),
            )
            created += 1 if row else 0
    return created


def _touch(tx, alert_id, **changes):
    # 只改通知计时列，不涨 revision（不打断页面上的“我来处理”）。
    sets = ",".join(f"{k}=%s" for k in changes)
    tx.execute(
        f"UPDATE farm.alerts SET {sets} WHERE organization_id=%s AND alert_id=%s",
        (*changes.values(), tx.org, alert_id),
    )


def _plan_log(tx, entry, alert, now, channels):
    kind, active = entry["kind"], alert["condition"] == "ACTIVE"
    if kind == "OPENED" and active:
        severity = (entry["payload"] or {}).get("severity") or alert["severity"]
        critical = severity == "CRITICAL"
        n = _add(
            tx,
            alert,
            _recipients(tx, alert),
            CRIT_CHANNELS if critical else WARN_CHANNELS,
            "OPEN",
            1,
            now,
            channels,
        )
        if critical:
            _touch(tx, alert["alert_id"], last_remind_at=now)
        return n
    if kind == "ESCALATED" and active:
        people = _recipients(tx, alert)
        if alert["handling"] != "NONE" and alert["claimed_by"]:
            people.append(alert["claimed_by"])
        n = _add(tx, alert, people, CRIT_CHANNELS, "ESCALATE", 1, now, channels)
        _touch(tx, alert["alert_id"], last_remind_at=now)
        return n
    if kind == "RECOVERED" and alert["claimed_by"]:
        return _add(tx, alert, [alert["claimed_by"]], WARN_CHANNELS, "RECOVER", 1, now, channels)
    return 0


def plan(tx, *, now, channels):
    """规划一轮通知，返回新写入的发送行数（含 SKIPPED）。同一公司同一时刻只有一个规划在跑。"""
    tx.require(READ)
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"alert-plan:{tx.org}",))
    created = 0
    logs = tx.all(
        "SELECT log_id,alert_id,kind,at,payload FROM farm.alert_logs"
        " WHERE organization_id=%s AND planned_at IS NULL "
        "ORDER BY at,log_id LIMIT %s",
        (tx.org, PLAN_BATCH),
    )
    alerts = _alert_rows(tx, {str(e["alert_id"]) for e in logs})
    for entry in logs:
        alert = alerts.get(str(entry["alert_id"]))
        if alert is not None:
            created += _plan_log(tx, entry, alert, now, channels)
            # 后续日志要看到本轮刚改的计时列。
            alerts.update(_alert_rows(tx, [str(entry["alert_id"])]))
    if logs:
        tx.execute(
            "UPDATE farm.alert_logs SET planned_at=%s WHERE organization_id=%s AND log_id=ANY(%s::uuid[])",
            (now, tx.org, [e["log_id"] for e in logs]),
        )
    for alert in tx.all(
        f"""SELECT {alert_cases._COLUMNS} {alert_cases._FROM}
 WHERE a.organization_id=%s AND a.condition='ACTIVE'
 AND a.handling='NONE' AND a.severity='CRITICAL' AND a.remind_count<%s
 AND coalesce(a.last_remind_at,a.opened_at)<=%s
 ORDER BY a.opened_at,a.alert_id LIMIT %s""",
        (tx.org, REMIND_MAX, now - REMIND_EVERY, SCAN_BATCH),
    ):
        seq = alert["remind_count"] + 1
        created += _add(tx, alert, _recipients(tx, alert), WARN_CHANNELS, "REMIND", seq, now, channels)
        _touch(tx, alert["alert_id"], remind_count=seq, last_remind_at=now)
    for alert in tx.all(
        f"""SELECT {alert_cases._COLUMNS} {alert_cases._FROM}
 WHERE a.organization_id=%s AND a.condition='ACTIVE'
 AND a.handling='NONE' AND a.severity='CRITICAL' AND a.notified_manager_at IS NULL AND a.opened_at<=%s
 ORDER BY a.opened_at,a.alert_id LIMIT %s""",
        (tx.org, now - MANAGER_AFTER, SCAN_BATCH),
    ):
        already = {str(u) for u in _recipients(tx, alert)}
        managers = [u for u in _managers(tx, alert) if str(u) not in already]
        created += _add(tx, alert, managers, CRIT_CHANNELS, "MANAGER", 1, now, channels)
        _touch(tx, alert["alert_id"], notified_manager_at=now)
    return created


# ---------------------------------------------------------------- 消息内容


def _local(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(LOCAL_ZONE).strftime("%Y-%m-%d %H:%M")


def _state_text(alert):
    state = alert_cases.display_state(alert)
    if state == "CLAIMED":
        return f"处理中·{alert['claimed_by_name'] or '有人'}"
    return {
        "OPEN": "无人处理",
        "HANDLED": "已处理·观察中",
        "RECOVERED": "已恢复",
        "AUTO_RECOVERED": "已恢复",
        "CLOSED": "已关闭",
    }.get(state, "")


def build_message(alert, purpose, seq=1):
    metrics = alert_settings._metric_lookup()
    device = alert["kind"] == "DEVICE"
    meta = metrics.get(alert["metric_code"], {})
    name = "设备" if device else (meta.get("name") or str(alert["metric_code"]))
    level = "严重" if alert["severity"] == "CRITICAL" else ""
    title = {
        "OPEN": "设备离线" if device else f"{name}{level}预警",
        "ESCALATE": f"{name}升级为严重",
        "REMIND": f"{name}严重预警无人处理·第{seq}次提醒",
        "MANAGER": f"{name}严重预警30分钟无人处理",
        "RECOVER": "设备已恢复数据" if device else f"{name}已恢复正常",
    }[purpose]
    place = "·".join(p for p in (alert.get("station_name"), alert.get("unit_name")) if p) or "未命名塘"
    if device:
        value = alert["threshold_text"] or "超过 30 分钟没有数据"
    else:
        number = alert_settings._num(alert["last_value"])
        value = f"{number}{meta.get('unit') or ''}" if number is not None else "暂无读数"
        if alert["threshold_text"]:
            value += f"（{alert['threshold_text']}）"
    when = alert["recovered_at"] if purpose == "RECOVER" and alert["recovered_at"] else alert["opened_at"]
    return {
        "title": title,
        "location": place,
        "state_text": _state_text(alert),
        "value_text": value,
        "time_text": _local(when),
        "alert_id": str(alert["alert_id"]),
        "organization_id": str(alert["organization_id"]),
        "test": False,
    }


def trial_message(organization_id, now):
    return {
        "title": "【测试】预警通知",
        "location": "测试提醒",
        "state_text": "测试消息，无需处理",
        "value_text": "收到即说明本通道可用",
        "time_text": _local(now),
        "alert_id": None,
        "organization_id": str(organization_id),
        "test": True,
    }


# ---------------------------------------------------------------- 分发


@contextmanager
def _session_lock(connect_factory, key):
    """会话级 advisory lock：覆盖外部发送，不持有业务事务。没有连接工厂（单元测试）时不加锁。"""
    if connect_factory is None:
        yield True
        return
    connection = connect_factory()
    try:
        connection.autocommit = True
        row = connection.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired", (key,)
        ).fetchone()
        yield row["acquired"] if isinstance(row, dict) else row[0]
    finally:
        connection.close()


def _set(tx, delivery_id, now, **changes):
    sets = ",".join(f"{k}=%s" for k in changes)
    tx.execute(
        f"UPDATE farm.alert_deliveries SET {sets},updated_at=%s WHERE organization_id=%s AND delivery_id=%s",
        (*changes.values(), now, tx.org, delivery_id),
    )


def _write_log(tx, delivery, kind, now, reason=None):
    who = tx.one("SELECT display_name FROM farm.business_users WHERE user_id=%s", (delivery["user_id"],))
    tx.insert(
        "alert_logs",
        {
            "organization_id": tx.org,
            "alert_id": delivery["alert_id"],
            "at": now,
            "kind": kind,
            "actor_id": None,
            "note": f"{(who or {}).get('display_name') or '接收人'}·{LABELS[delivery['channel']]}"
            + (f"：{reason}" if reason else ""),
            "payload": Jsonb(
                {
                    "user_id": str(delivery["user_id"]),
                    "channel": delivery["channel"],
                    "purpose": delivery["purpose"],
                    "seq": delivery["seq"],
                    "reason": reason,
                }
            ),
            "planned_at": now,  # 结果日志不再被规划器扫描
        },
    )


def _moot(alert, purpose):
    if purpose in TIMED_PURPOSES and alert["condition"] != "ACTIVE":
        return ENDED_REASON
    if purpose in {"REMIND", "MANAGER"} and alert["handling"] != "NONE":
        return CLAIMED_REASON
    return None


def _access(tx, alert):
    user = tx.one("SELECT status FROM farm.business_users WHERE user_id=%s", (tx.actor,))
    if not user or user["status"] != "ACTIVE":
        return INACTIVE_REASON
    try:
        tx.require(READ)
        if alert["unit_id"] is not None:
            tx.resource("unit", alert["unit_id"])
        elif not (tx.is_company_permission_owner() or tx.membership()["scope_mode"] == "ALL_COMPANY"):
            return NO_ACCESS_REASON
    except FarmError as error:
        if error.status in {401, 403, 404}:
            return NO_ACCESS_REASON
        raise
    return None


def _reserve(tx, delivery_id, channels, now):
    """在收件人自己的事务里：核验仍应发送、占用额度、标记发送中。"""
    d = tx.one(
        "SELECT * FROM farm.alert_deliveries WHERE organization_id=%s AND delivery_id=%s FOR UPDATE",
        (tx.org, delivery_id),
    )
    if not d or d["status"] not in {"PENDING", "SENDING"}:
        return None
    if d["status"] == "SENDING":
        # 拿到了这条的会话锁 = 上次发送进程已不在；送达与否无法确认，不重发。
        _set(tx, delivery_id, now, status="FAILED", reason=UNKNOWN_RESULT, next_attempt_at=None)
        _write_log(tx, d, "NOTIFY_FAILED", now, UNKNOWN_RESULT)
        return {"outcome": "failed"}
    if d["next_attempt_at"] is not None and d["next_attempt_at"] > now:
        return None
    alert = _alert_rows(tx, [str(d["alert_id"])]).get(str(d["alert_id"]))
    channel = channels.get(d["channel"])
    reason = (
        _moot(alert, d["purpose"])
        or _access(tx, alert)
        or (NOT_CONFIGURED[d["channel"]] if channel is None else None)
    )
    target = None
    if reason is None:
        try:
            target = channel.reserve(tx, d["user_id"], now=now)
        except ChannelUnavailable as unavailable:
            reason = unavailable.reason
    if reason is not None:
        _set(tx, delivery_id, now, status="SKIPPED", reason=reason, next_attempt_at=None)
        return {"outcome": "skipped"}
    attempts = d["attempts"] + 1
    _set(tx, delivery_id, now, status="SENDING", attempts=attempts)
    return {
        "outcome": "send",
        "delivery": {**d, "attempts": attempts},
        "target": target,
        "message": build_message(alert, d["purpose"], d["seq"]),
    }


def _finish(tx, delivery, channel, target, receipt, error, now):
    current = tx.one(
        "SELECT status FROM farm.alert_deliveries WHERE organization_id=%s AND delivery_id=%s FOR UPDATE",
        (tx.org, delivery["delivery_id"]),
    )
    if not current or current["status"] != "SENDING":
        return None
    if error is None:
        _set(
            tx,
            delivery["delivery_id"],
            now,
            status="SENT",
            reason=None,
            next_attempt_at=None,
            provider_message_id=(receipt or {}).get("provider_message_id"),
        )
        _write_log(tx, delivery, "NOTIFIED", now)
        return "sent"
    if not error.unknown:
        channel.release(tx, target, error)
    if error.retryable and delivery["attempts"] < MAX_ATTEMPTS:
        _set(
            tx,
            delivery["delivery_id"],
            now,
            status="PENDING",
            reason=error.reason,
            next_attempt_at=now + RETRY_AFTER,
        )
        return "failed"
    _set(tx, delivery["delivery_id"], now, status="FAILED", reason=error.reason, next_attempt_at=None)
    _write_log(tx, delivery, "NOTIFY_FAILED", now, error.reason)
    return "failed"


def _send(channel, target, message, key):
    try:
        return channel.send(target, message, key=key), None
    except ChannelError as error:
        return None, error
    except Exception:
        log.warning("alert delivery: channel %s raised unexpectedly", getattr(channel, "name", "?"))
        return None, ChannelError(UNKNOWN_RESULT, code="SEND_RESULT_UNKNOWN", unknown=True)


def dispatch(service, actor, org, *, channels, now=None, limit=50):
    """发送到期的发送行；返回本轮 {sent, failed（含已安排重试）, skipped}。"""
    now = now or datetime.now(UTC)
    counts = {"sent": 0, "failed": 0, "skipped": 0}

    def due(tx):
        tx.require(READ)
        return tx.all(
            """SELECT delivery_id,user_id FROM farm.alert_deliveries WHERE organization_id=%s
 AND (status='SENDING' OR (status='PENDING' AND (next_attempt_at IS NULL OR next_attempt_at<=%s)))
 ORDER BY created_at,delivery_id LIMIT %s""",
            (org, now, limit),
        )

    connect_factory = getattr(getattr(service, "repository", None), "connect_factory", None)
    for row in service.run(actor, org, due):
        with _session_lock(connect_factory, f"alert-delivery:{row['delivery_id']}") as acquired:
            outcome = _deliver_one(service, org, row, channels, now) if acquired else None
        if outcome:
            counts[outcome] += 1
    return counts


def _deliver_one(service, org, row, channels, now):
    """一条发送：收件人事务里占用 → 事务外发送 → 收件人事务里写回。返回 sent/failed/skipped 或 None。"""
    recipient = {"user_id": row["user_id"]}
    prepared = service.run(recipient, org, lambda tx: _reserve(tx, row["delivery_id"], channels, now))
    if not prepared or prepared["outcome"] != "send":
        return prepared and prepared["outcome"]
    delivery, target = prepared["delivery"], prepared["target"]
    channel = channels[delivery["channel"]]
    key = f"{delivery['delivery_id']}-{delivery['attempts']}"
    receipt, error = _send(channel, target, prepared["message"], key)
    return service.run(recipient, org, lambda tx: _finish(tx, delivery, channel, target, receipt, error, now))


# ---------------------------------------------------------------- 测试提醒 / 我的通道


def _prepare_test(tx, user_id, channels, body, now):
    tx.require(READ)
    if str(tx.actor) != str(user_id):
        fail("SCOPE_FORBIDDEN", "测试提醒只能发给自己", 403)
    old = tx.one(
        "SELECT response FROM farm.command_receipts WHERE actor_id=%s AND client_command_id=%s "
        "AND organization_id=%s AND route_key='alert-test'",
        (tx.actor, body.client_command_id, tx.org),
    )
    if old:
        return {"replayed": True, "response": {**old["response"], "replayed": True}}
    recent = tx.one(
        """SELECT count(*) FILTER (WHERE committed_at>now()-make_interval(secs=>%s))::int AS cooldown,
 count(*)::int AS today FROM farm.command_receipts WHERE actor_id=%s AND organization_id=%s
 AND route_key='alert-test' AND committed_at>now()-interval '1 day'""",
        (TEST_COOLDOWN_SECONDS, tx.actor, tx.org),
    )
    if recent["cooldown"]:
        fail("ALERT_TEST_TOO_FREQUENT", "测试提醒刚发过，请稍后再试", 429)
    if recent["today"] >= TEST_DAILY_LIMIT:
        fail("ALERT_TEST_TOO_FREQUENT", "今天测试次数太多了，请明天再试", 429)
    items = []
    for name in CHANNELS:
        channel = channels.get(name)
        if channel is None:
            items.append({"channel": name, "status": "NOT_CONFIGURED", "reason": NOT_CONFIGURED[name]})
            continue
        ok, reason = channel.available(tx, user_id, now=now)
        if ok:
            try:
                items.append({"channel": name, "target": channel.reserve(tx, user_id, now=now)})
                continue
            except ChannelUnavailable as unavailable:
                reason = unavailable.reason
        items.append({"channel": name, "status": "SKIPPED", "reason": reason})
    return {"replayed": False, "items": items, "organization_id": str(tx.org)}


def _finish_test(tx, body, outcomes, channels):
    for item, error in outcomes:
        if error is not None and not error.unknown and "target" in item:
            channels[item["channel"]].release(tx, item["target"], error)
    results = [{k: item.get(k) for k in ("channel", "status", "reason")} for item, _ in outcomes]
    return tx.command("alert-test", body, lambda: {"results": results})


def send_test(tx_factory, user_id, channels, *, body, connect_factory=None, now=None):
    """给自己按每个通道各发一条【测试】消息；不建预警、不写发送记录。
    tx_factory(fn) 以本人身份开事务执行 fn；同一人同一时刻只有一个测试在发（会话锁）。"""
    now = now or datetime.now(UTC)
    with _session_lock(connect_factory, f"alert-test:{user_id}") as acquired:
        if not acquired:
            fail("ALERT_TEST_BUSY", "测试提醒正在发送，请稍候", 409)
        prepared = tx_factory(lambda tx: _prepare_test(tx, user_id, channels, body, now))
        if prepared["replayed"]:
            return prepared["response"]
        message = trial_message(prepared["organization_id"], now)
        outcomes = []
        for item in prepared["items"]:
            if "target" not in item:
                outcomes.append((item, None))
                continue
            key = f"test-{body.client_command_id}-{item['channel']}"
            receipt, error = _send(channels[item["channel"]], item["target"], message, key)
            item = {
                **item,
                "status": "SENT" if error is None else "FAILED",
                "reason": None if error is None else error.reason,
            }
            outcomes.append((item, error))
        return tx_factory(lambda tx: _finish_test(tx, body, outcomes, channels))


def my_channels(tx, channels):
    tx.require(READ)
    miniapp = channels.get("MINIAPP")
    remaining = (miniapp.remaining(tx, tx.actor) or 0) if miniapp is not None else 0
    bound = tx.one(
        "SELECT 1 AS x FROM farm.alert_channel_bindings"
        " WHERE organization_id=%s AND user_id=%s AND channel='WECHAT_OA'",
        (tx.org, tx.actor),
    )
    verified = tx.one(
        "SELECT 1 AS x FROM farm.business_users"
        " WHERE user_id=%s AND phone IS NOT NULL AND phone_verified_at IS NOT NULL",
        (tx.actor,),
    )
    return {
        "miniapp": {
            "configured": miniapp is not None,
            "available": miniapp is not None and remaining > 0,
            "remaining": remaining,
        },
        "oa": {"configured": "WECHAT_OA" in channels, "bound": bool(bound)},
        "sms": {"configured": "SMS" in channels, "phone_verified": bool(verified)},
    }
