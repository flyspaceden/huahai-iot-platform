"""果园摄像头例行任务 camera-routine：按每台盒子的拍照计划生成拍照轮次（迁移 122），
再把过去的日子逐天算成存证摘要（迁移 153）。

轮次由库函数 farm.camera_round_ensure（迁移 121）建；这里只决定该建哪些时刻。盒子整天没上线时，
也要靠这里把轮次建出来，页面才能显示“没收到”。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

LOCAL = ZoneInfo("Asia/Shanghai")
DEFAULT_CAPTURE_MINUTES = (420, 540, 660, 780, 900, 1020)  # 没有拍照计划行时用，和 farm.camera_schedules 的列默认值一致

# 一台盒子手动选的时刻、今天一共拍哪些（加上日出日落，迁移 161；没有计划行时为空）和 since = 这台盒子最早有视角可拍的时刻（含已拆的相机）：更早的建不出轮次，不用去试
PLAN = """
SELECT s.capture_minutes, farm.camera_day_minutes(%(gateway)s, %(today)s) AS today, s.updated_at AS plan_changed_at,
       (SELECT max(t.updated_at) FROM iot.stations t JOIN farm.cameras c ON c.station_id=t.station_id
        WHERE c.organization_id=%(org)s AND c.gateway_id=%(gateway)s) AS base_changed_at,
       (SELECT min(greatest(c.activated_at, v.created_at)) FROM farm.cameras c
        JOIN farm.camera_views v ON v.organization_id=c.organization_id AND v.camera_id=c.camera_id
        WHERE c.organization_id=%(org)s AND c.gateway_id=%(gateway)s) AS since
FROM (SELECT 1) one
LEFT JOIN farm.camera_schedules s ON s.organization_id=%(org)s AND s.gateway_id=%(gateway)s
"""


def _due(plan, now):
    """北京时间昨天和今天、已到点的拍照时刻。

    有计划行时只要最近一次改计划之后的：盒子当时没按新计划拍，补出来的旧轮次会被误报“没收到”，
    而轮次只追加、改不回来。代价是改计划前漏建的轮次不再补。
    日出日落同理：只要基地最近一次改动之后的，也不补昨天的。"""
    if plan["since"] is None:  # 还没有视角
        return []
    today = now.astimezone(LOCAL).replace(hour=0, minute=0, second=0, microsecond=0)
    changed = plan["plan_changed_at"]
    own = DEFAULT_CAPTURE_MINUTES if changed is None else plan["capture_minutes"]
    slots = [day + timedelta(minutes=minute) for day in (today - timedelta(days=1), today) for minute in own]
    sun = [today + timedelta(minutes=minute) for minute in plan["today"] or () if minute not in own]
    slots += [slot for slot in sun if slot > plan["base_changed_at"]]
    return [slot for slot in slots
            if plan["since"] <= slot <= now and (changed is None or slot > changed)]


def _create_rounds(tx, gateway_id, now):
    """只对还没有的时刻建轮次；返回这次新建的个数（那一刻一个视角都没有时库函数返回空，不算）。"""
    slots = _due(tx.one(PLAN, {"org": tx.org, "gateway": gateway_id, "today": now.astimezone(LOCAL).date()}), now)
    if not slots:
        return 0
    existing = {row["scheduled_at"] for row in tx.all(
        "SELECT scheduled_at FROM farm.camera_rounds "
        "WHERE organization_id=%s AND gateway_id=%s AND scheduled_at=ANY(%s)",
        (tx.org, gateway_id, slots))}
    ensure = "SELECT farm.camera_round_ensure(%s,%s) AS round_id"
    return sum(tx.one(ensure, (gateway_id, slot))["round_id"] is not None
               for slot in slots if slot not in existing)


def camera_routine_once(service, actor: dict, company_id: UUID, *, now: datetime | None = None) -> dict:
    """一家公司一轮。每台有在用相机的盒子一个事务，一台出错不影响其他盒子。从不抛异常。

    返回 {"rounds_created": 新建的轮次数, "days_sealed": 新写的摘要天数}；
    盒子清单读不出来时返回 {"state": "failed"}，
    有盒子或摘要出错时几个键都有。"""
    at = now or datetime.now(UTC)
    try:
        boxes = service.run(actor, company_id, lambda tx: [str(row["gateway_id"]) for row in tx.all(
            "SELECT DISTINCT gateway_id FROM farm.cameras WHERE organization_id=%s AND status='ACTIVE'",
            (tx.org,))])
    except Exception as error:
        log.error("拍照轮次这一轮没做成，下一轮再试：公司 %s（%s）",
                  company_id, getattr(error, "code", type(error).__name__))
        return {"state": "failed"}
    created, failed = 0, False
    for gateway_id in boxes:
        try:
            created += service.run(
                actor, company_id, lambda tx, gateway_id=gateway_id: _create_rounds(tx, gateway_id, at))
        except Exception as error:
            failed = True
            log.error("盒子的拍照轮次没建成，下一轮再试：公司 %s 盒子 %s（%s）",
                      company_id, gateway_id, getattr(error, "code", type(error).__name__))
    sealed = 0
    try:
        sealed = service.run(
            actor, company_id, lambda tx: tx.one("SELECT farm.camera_evidence_seal(31) AS days")["days"])
    except Exception as error:
        failed = True
        log.error("存证摘要没算成，下一轮再补：公司 %s（%s）",
                  company_id, getattr(error, "code", type(error).__name__))
    return {"rounds_created": created, "days_sealed": sealed, **({"state": "failed"} if failed else {})}
