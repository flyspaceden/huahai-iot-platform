"""保险接收人的预警提醒：排队（随养殖公司的通知规划）与发送（通知进程每轮顺带）。

只发水质预警的三种提醒：新预警 OPEN、升级 ESCALATE、恢复 RECOVER。接收人、资格复核、发送记录全部在
076 的数据库函数里（平台级表 farm.insurer_alert_deliveries，运行账号不能直接读写），
不写 farm.alert_deliveries / farm.alert_logs，养殖公司任何页面都看不到保险公司的人。

发送：每条在公司级事务（通知进程的任务身份）里 reserve（再判一次资格、占用小程序额度、置发送中）→
事务外调通道的 send_to → 公司级事务里 finish（SENT / FAILED；
可重试的失败 60 秒后由 insurer_alert_due 再取，最多 3 次；不可重试的记 FAILED_FINAL，不再取。
服务号 WECHAT_43004（已取消关注）由 077 的 finish 顺带把这个人的服务号绑定改成未关注）。
通道没配置：给 reserve 传 NULL，记 SKIPPED / NOT_CONFIGURED（不扣额度、不再重试）。
"""

from __future__ import annotations

import logging
from datetime import datetime
from urllib.parse import urlencode

from psycopg import errors as pg_errors

from . import alert_settings
from .alert_channels import LOCAL_ZONE, NOTIFICATION_PAGE, ChannelError

log = logging.getLogger(__name__)

PURPOSE_BY_LOG = {"OPENED": "OPEN", "ESCALATED": "ESCALATE", "RECOVERED": "RECOVER"}
SEND_UNKNOWN = "SEND_RESULT_UNKNOWN"
ENQUEUE_SQL = "SELECT farm.insurer_alert_enqueue(%s,%s) AS n"
PLACE_LIMIT = 20
# 并发冲突要让整个事务按现有机制重试，不能在保存点里吞掉（吞掉后保险接收人就漏排了）
RETRY_ERRORS = (pg_errors.SerializationFailure, pg_errors.DeadlockDetected)


def _local(value):
    # 与 alert_delivery._local 相同（不从那里导入：alert_delivery 规划时要调本模块）
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(LOCAL_ZONE).strftime("%Y-%m-%d %H:%M")


def plan_log(tx, alert, log_kind):
    """和养殖公司的规划同一个事务（保存点内）：给这条处理记录对应的保险接收人排队，返回新排的行数。"""
    purpose = PURPOSE_BY_LOG.get(log_kind)
    if alert.get("kind") != "WATER" or purpose is None:
        return 0
    # 保存点：保险这边出错（函数缺失…）只回滚这一步，不拖垮养殖公司的规划；
    # 序列化冲突、死锁照样抛出，由整个事务重试
    try:
        with tx.connection.transaction():
            row = tx.one(ENQUEUE_SQL, (alert["alert_id"], purpose))
    except RETRY_ERRORS:
        raise
    except Exception as error:
        log.warning("insurer alert enqueue %s failed (%s)", alert["alert_id"], type(error).__name__)
        return 0
    return int((row or {}).get("n") or 0)


def _place(parts, limit=PLACE_LIMIT):
    """公司·基地·塘名，最多 limit 字：先截公司名、再截基地名（末尾加“…”，至少留 1 个字，还超就整段去掉），
    塘名始终完整；只有塘名自己超过 limit 字才截塘名。"""
    parts = [p for p in parts if p]
    if not parts:
        return "未命名塘"
    text = "·".join(parts)
    if len(text) <= limit:
        return text
    *heads, pond = parts
    if len(pond) > limit:
        return pond[: limit - 1] + "…"
    for i, head in enumerate(heads):
        over = len("·".join([*heads, pond])) - limit
        if over <= 0:
            break
        keep = max(len(head) - over - 1, 1)
        if keep < len(head):
            heads[i] = head[:keep] + "…"
    while heads and len("·".join([*heads, pond])) > limit:
        heads.pop(0)
    return "·".join([*heads, pond])


def build_message(row):
    """reserve 的返回 → 提醒内容（不带阈值、不带人名；位置是 公司·基地·塘名）。纯函数。"""
    alert, purpose = row["alert"], row["purpose"]
    meta = alert_settings._metric_lookup().get(alert.get("metric_code"), {})
    name = meta.get("name") or str(alert.get("metric_code"))
    level = "严重" if alert.get("severity") == "CRITICAL" else ""
    title = {
        "OPEN": f"{name}{level}预警",
        "ESCALATE": f"{name}升级为严重",
        "RECOVER": f"{name}已恢复正常",
    }[purpose]
    place = _place((alert.get("organization_name"), alert.get("station_name"), alert.get("unit_name")))
    raw = alert.get("last_value")
    # jsonb 里的数值读出来是 float：转成字符串再交给 Decimal，避免 3.2 变成一长串二进制尾数
    number = alert_settings._num(str(raw)) if raw is not None else None
    value = f"{number}{meta.get('unit') or ''}" if number is not None else "暂无读数"
    if purpose == "RECOVER" and alert.get("recovered_at"):
        when = alert["recovered_at"]
    elif purpose == "ESCALATE":
        when = alert.get("critical_since") or alert["opened_at"]
    else:
        when = alert["opened_at"]
    query = {"insurer": "1", "unit_id": str(alert["unit_id"]), "alert_id": str(alert["alert_id"])}
    return {
        "title": title,
        "location": place,
        "state_text": "已恢复" if purpose == "RECOVER" else "进行中",
        "value_text": value,
        "time_text": _local(when),
        "page": NOTIFICATION_PAGE + "?" + urlencode(query),
    }


FINISH_TRIES = 3


def _finish(service, actor, org, delivery_id, status, reason=None, message_id=None):
    """回写结果。结果已确定、只是写库可能失败：共试 3 次（照 alert_delivery._deliver_one），
    免得停在 SENDING 被 30 分钟收尾成 UNKNOWN_RESULT（OPEN 记成未知就收不到恢复提醒）。"""
    for attempt in range(FINISH_TRIES):
        try:
            service.run(
                actor,
                org,
                lambda tx: tx.execute(
                    "SELECT farm.insurer_alert_finish(%s,%s,%s,%s)", (delivery_id, status, reason, message_id)
                ),
            )
            return
        except Exception as failure:
            log.warning("insurer alert %s: write-back failed (%s)", delivery_id, type(failure).__name__)
            if attempt == FINISH_TRIES - 1:
                raise


def _send(channel, row, delivery_id):
    message = build_message(row)
    if row["channel"] == "WECHAT_OA":
        # 同一条发送记录每次重试用同一个 client_msg_id，微信可据此去重
        return channel.send_to(row["to"], message, page=message["page"], client_msg_id=str(delivery_id))
    return channel.send_to(row["to"], message, page=message["page"])


def _deliver_one(service, actor, org, delivery_id, channels):
    """一条：公司级事务里 reserve → 事务外发送 → 公司级事务里 finish。
    返回 sent / failed / skipped 或 None。"""
    mini, oa = channels.get("MINIAPP"), channels.get("WECHAT_OA")
    # 通道没配置（或本机演练通道没有这些属性）传 NULL：reserve 记 SKIPPED / NOT_CONFIGURED，不扣额度
    config = (getattr(mini, "appid", None), getattr(oa, "appid", None), getattr(mini, "template_id", None))
    row = service.run(
        actor,
        org,
        lambda tx: tx.one("SELECT farm.insurer_alert_reserve(%s,%s,%s,%s) AS r", (delivery_id, *config)),
    )
    row = (row or {}).get("r")
    if not row:
        return None  # 已被别的进程取走、已发或已跳过
    if row.get("skipped"):
        return "skipped"
    channel = channels[row["channel"]]
    try:
        message_id = _send(channel, row, delivery_id)
    except ChannelError as error:
        # 不可重试（含 WECHAT_43004 已取消关注、结果不明）记 FAILED_FINAL，以后不再取到
        status = "FAILED" if error.retryable else "FAILED_FINAL"
        _finish(service, actor, org, delivery_id, status, error.code)
        return "failed"
    except Exception as error:
        # 意外异常：发没发出去不知道。结果不明不重发，记 FAILED_FINAL
        log.warning("insurer alert %s: channel raised unexpectedly (%s)", delivery_id, type(error).__name__)
        _finish(service, actor, org, delivery_id, "FAILED_FINAL", SEND_UNKNOWN)
        return "failed"
    _finish(service, actor, org, delivery_id, "SENT", None, message_id)
    return "sent"


def dispatch(service, actor, organization_id, channels, *, limit=50):
    """发送本公司到期的保险提醒；返回处理的条数（发出、失败、跳过都算）。逐条隔离，某条出错不拖住整轮。
    没配置的通道由 reserve 记成 SKIPPED / NOT_CONFIGURED。"""

    def due(tx):
        row = tx.one("SELECT farm.insurer_alert_due(%s) AS items", (limit,))
        return [str(d["delivery_id"]) for d in (row or {}).get("items") or []]

    processed = 0
    for delivery_id in service.run(actor, organization_id, due):
        try:
            outcome = _deliver_one(service, actor, organization_id, delivery_id, channels)
        except Exception as error:
            # reserve 或 finish 写库出错：只影响这一条。停在 SENDING 的由 insurer_alert_due 30 分钟后收尾。
            log.warning("insurer alert %s: dispatch failed (%s)", delivery_id, type(error).__name__)
            outcome = None
        processed += 1 if outcome else 0
    return processed
