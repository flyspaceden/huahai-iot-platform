"""保险接收人的预警提醒：排队（随养殖公司的通知规划）与发送（通知进程每轮顺带）。

只发水质预警的三种提醒：新预警 OPEN、升级 ESCALATE、恢复 RECOVER。接收人、资格复核、发送记录全部在
076 的数据库函数里（平台级表 farm.insurer_alert_deliveries，运行账号不能直接读写），
不写 farm.alert_deliveries / farm.alert_logs，养殖公司任何页面都看不到保险公司的人。

发送：每条在公司级事务（通知进程的任务身份）里 reserve（再判一次资格、占用小程序额度、置发送中）→
事务外调通道的 send_to → 公司级事务里 finish（SENT / FAILED；
失败 60 秒后由 insurer_alert_due 再取，最多 3 次）。
通道没配置：不调 reserve（否则会被记成 NOT_BOUND / NO_CREDIT），见 dispatch 的说明。
"""

from __future__ import annotations

import logging
from datetime import datetime
from urllib.parse import urlencode

from . import alert_settings
from .alert_channels import LOCAL_ZONE, NOTIFICATION_PAGE, ChannelError

log = logging.getLogger(__name__)

PURPOSE_BY_LOG = {"OPENED": "OPEN", "ESCALATED": "ESCALATE", "RECOVERED": "RECOVER"}
SEND_UNKNOWN = "SEND_RESULT_UNKNOWN"


def _local(value):
    # 与 alert_delivery._local 相同（不从那里导入：alert_delivery 规划时要调本模块）
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(LOCAL_ZONE).strftime("%Y-%m-%d %H:%M")


def plan_log(tx, alert, log_kind):
    """和养殖公司的规划同一个事务：给这条处理记录对应的保险接收人排队，返回新排的行数。"""
    purpose = PURPOSE_BY_LOG.get(log_kind)
    if alert.get("kind") != "WATER" or purpose is None:
        return 0
    row = tx.one("SELECT farm.insurer_alert_enqueue(%s,%s) AS n", (alert["alert_id"], purpose))
    return int((row or {}).get("n") or 0)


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
    place = (
        "·".join(
            p
            for p in (alert.get("organization_name"), alert.get("station_name"), alert.get("unit_name"))
            if p
        )
        or "未命名塘"
    )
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


def _finish(service, actor, org, delivery_id, status, reason=None, message_id=None):
    service.run(
        actor,
        org,
        lambda tx: tx.execute(
            "SELECT farm.insurer_alert_finish(%s,%s,%s,%s)", (delivery_id, status, reason, message_id)
        ),
    )


def _send(channel, row, delivery_id):
    message = build_message(row)
    if row["channel"] == "WECHAT_OA":
        # 同一条发送记录每次重试用同一个 client_msg_id，微信可据此去重
        return channel.send_to(row["to"], message, page=message["page"], client_msg_id=str(delivery_id))
    return channel.send_to(row["to"], message, page=message["page"])


def _deliver_one(service, actor, org, delivery_id, channels):
    """一条：公司级事务里 reserve → 事务外发送 → 公司级事务里 finish。
    返回 sent / failed / skipped 或 None。"""
    mini, oa = channels["MINIAPP"], channels["WECHAT_OA"]
    row = service.run(
        actor,
        org,
        lambda tx: tx.one(
            "SELECT farm.insurer_alert_reserve(%s,%s,%s,%s) AS r",
            (delivery_id, mini.appid, oa.appid, mini.template_id),
        ),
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
        _finish(service, actor, org, delivery_id, "FAILED", error.code)
        return "failed"
    except Exception as error:
        log.warning("insurer alert %s: channel raised unexpectedly (%s)", delivery_id, type(error).__name__)
        _finish(service, actor, org, delivery_id, "FAILED", SEND_UNKNOWN)
        return "failed"
    _finish(service, actor, org, delivery_id, "SENT", None, message_id)
    return "sent"


def dispatch(service, actor, organization_id, channels, *, limit=50):
    """发送本公司到期的保险提醒；返回处理的条数（发出、失败、跳过都算）。逐条隔离，某条出错不拖住整轮。

    两个通道要都配置好才发：运行账号读不到发送表，insurer_alert_due 只给编号、不给通道，
    reserve 之前分不出哪条属于没配置的通道；而 reserve 会把没配置的通道
    记成 NOT_BOUND / NO_CREDIT（永久跳过），
    insurer_alert_finish 又只收 SENDING 的行。所以任一通道没配置时本轮不取、不动，行留在 PENDING 等配置好。
    """
    if channels.get("MINIAPP") is None or channels.get("WECHAT_OA") is None:
        return 0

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
