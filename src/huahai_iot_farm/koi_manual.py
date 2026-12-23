"""锦鲤通道：手工水质填数（KH / GH / 余氯 / 氨氮 / 亚硝酸盐 / 硝酸盐）。

- 提交：要“填手工水质”（koi.water.submit）+ 这口鱼池在自己的范围内 + 当前公司是锦鲤；
  按命令编号幂等（同一编号重放返回原结果，换内容 409）。余氯检出即危险，回一句处置提示。
- 列表：要“看读数”（iot.telemetry.read），含已作废的（标 voided），按测量时间倒序；
  每条带 can_void（当前用户能否作废：未作废，且是录入人本人或能改提醒设置的人）。
- 作废：只有录入人本人或能改提醒设置（iot.alerts.configure）的人；只作废不删除。
- latest / points：给后面的鱼池看板、指标曲线共用（调用方自己先核权限与范围），都不含已作废的。
- require_koi：当前公司不是锦鲤时 409 KOI_ONLY（锦鲤接口共用）。
"""

from __future__ import annotations

import math
from decimal import Decimal

from .koi_indicators import INDICATORS, rate
from .record_lists import LOCAL_DAY
from .repository import day_range, fail, narrow

SUBMIT = "koi.water.submit"
READ = "iot.telemetry.read"
CONFIGURE = "iot.alerts.configure"
# 锦鲤通道新增的指标编码：只给锦鲤公司看、只许锦鲤公司选（水产养殖公司的指标目录与改动前一致）
KOI_ONLY_METRICS = frozenset({41212, 41213})
CHLORINE_WARNING = "检出余氯，对锦鲤有毒：请立即停止进水并除氯。"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def require_koi(tx) -> None:
    """当前公司不是锦鲤养殖场时拒绝（水产养殖公司看不到、也用不了锦鲤接口）。"""
    if not is_koi(tx):
        fail("KOI_ONLY", "这个功能只对锦鲤养殖场开放", 409)


def is_koi(tx) -> bool:
    row = tx.one("SELECT farm.company_business_type() AS business_type")
    return bool(row) and row["business_type"] == "KOI"


def hidden_metric_codes(tx) -> frozenset[int]:
    """当前公司看不到、也不能选的指标编码：非锦鲤公司是锦鲤专用编码，锦鲤公司为空。"""
    return frozenset() if is_koi(tx) else KOI_ONLY_METRICS


def company_metric_options(tx, options) -> list[dict]:
    """给公司看的指标目录 / 可选项（每项带 code）：非锦鲤公司去掉锦鲤专用编码。

    目录里本来就没有锦鲤专用编码时不查公司类型（原样返回，不多一次查询）。"""
    options = list(options)
    if not any(int(o["code"]) in KOI_ONLY_METRICS for o in options):
        return options
    hidden = hidden_metric_codes(tx)
    return [o for o in options if int(o["code"]) not in hidden]


def require_company_metrics(tx, codes, message="请选择不重复的已登记数值指标", reason="VALIDATION_FAILED"):
    """保存时校验：非锦鲤公司不能选锦鲤专用编码（与目录里没有这个指标一样拒绝）。没选锦鲤专用编码时不查公司类型。"""
    codes = list(codes)
    if not any(code in KOI_ONLY_METRICS for code in codes):
        return
    hidden = hidden_metric_codes(tx)
    if any(code in hidden for code in codes):
        fail(reason, message, 422)


def hide_koi_items(tx) -> bool:
    """当前公司不是锦鲤：给公司看的权限清单 / 职责默认 / 个人调整里去掉锦鲤专用项（界面与改动前一致）。"""
    return not is_koi(tx)


def visible_catalog(tx) -> list[dict]:
    """给公司看的农事权限目录（PERMISSION_CATALOG）：非锦鲤公司去掉锦鲤专用码。"""
    from .permission_items import KOI_ONLY_FARM_CODES
    from .permissions import PERMISSION_CATALOG

    if not hide_koi_items(tx):
        return PERMISSION_CATALOG
    return [p for p in PERMISSION_CATALOG if p["code"] not in KOI_ONLY_FARM_CODES]


def actor_in_koi_company(tx) -> bool:
    """无公司上下文（身份级）时：本人是否在任一锦鲤公司在职，决定是否显示锦鲤专用项。"""
    row = tx.one(
        """SELECT EXISTS(SELECT 1 FROM farm.company_memberships m JOIN iot.organizations o USING(organization_id)
 WHERE m.user_id=%s AND m.status='ACTIVE' AND o.business_type='KOI') AS koi""",
        (tx.actor,),
    )
    return bool(row and row["koi"])


def _manual_indicator(key):
    item = INDICATORS.get(key)
    if item is None or not item.manual_allowed:
        fail("VALIDATION_FAILED", "这个指标不能手工填写", 422)
    return item


def _number(value) -> float:
    return float(value) if isinstance(value, Decimal) else value


def _warning(indicator, value):
    return CHLORINE_WARNING if indicator == "chlorine" and value > 0 else None


def submit(tx, unit_id, body):
    # 先判公司类型：非锦鲤公司一律 409，不因塘不存在 / 不在范围先回 404
    require_koi(tx)
    tx.require(SUBMIT)
    tx.resource("unit", unit_id)

    def apply():
        item = _manual_indicator(body.indicator)
        value = body.value
        if not math.isfinite(value) or value < item.sane_min or value > item.sane_max:
            unit = f" {item.unit}" if item.unit else ""
            fail(
                "VALIDATION_FAILED",
                f"{item.name}的数值超出合理范围（{item.sane_min:g}–{item.sane_max:g}{unit}），请核对后再填",
                422,
            )
        row = tx.one(
            """INSERT INTO farm.koi_manual_readings(organization_id,unit_id,indicator,value,measured_at,recorded_by)
 VALUES(%s,%s,%s,%s,%s,%s) RETURNING reading_id""",
            (tx.org, unit_id, item.key, Decimal(repr(value)), body.measured_at, tx.actor),
        )
        return {
            "reading_id": row["reading_id"],
            "unit_id": unit_id,
            "indicator": item.key,
            "value": value,
            "level": rate(item.key, value),
            "warning": _warning(item.key, value),
        }

    return tx.command(f"koi-manual-reading:{unit_id}", body, apply)


def readings(tx, unit_id, indicator=None, limit=DEFAULT_LIMIT, *, offset=None, date_from=None, date_to=None):
    """offset 给了就从第几条往后取，附总数；不给照旧只取最近的 limit 条。日期按测的那天（北京时间）。"""
    require_koi(tx)
    tx.require(READ)
    tx.resource("unit", unit_id)
    if indicator is not None:
        _manual_indicator(indicator)
    if not 1 <= limit <= MAX_LIMIT:
        fail("VALIDATION_FAILED", f"limit 须在 1–{MAX_LIMIT} 之间", 422)
    extra, chosen = narrow(
        ("r.indicator=%s", indicator), *day_range(LOCAL_DAY.format("r.measured_at"), date_from, date_to)
    )
    source = f"FROM farm.koi_manual_readings r WHERE r.organization_id=%s AND r.unit_id=%s{extra}"
    args = [tx.org, unit_id, *chosen]
    rows = tx.all(
        f"""SELECT r.reading_id,r.indicator,r.value,r.measured_at,r.voided_at,r.recorded_by,
 (SELECT u.display_name FROM farm.business_users u WHERE u.user_id=r.recorded_by) AS recorded_by_name
 {source} ORDER BY r.measured_at DESC, r.recorded_at DESC, r.reading_id LIMIT %s OFFSET %s""",
        [*args, limit, offset or 0],
    )
    # 能不能作废与作废接口同一口径：录入人本人，或能改提醒设置的人；已作废的不再给作废
    can_configure = CONFIGURE in tx.permissions()
    return {
        "items": [
            {
                "reading_id": r["reading_id"],
                "indicator": r["indicator"],
                "value": _number(r["value"]),
                "level": rate(r["indicator"], _number(r["value"])),
                "measured_at": r["measured_at"],
                "recorded_by_name": r["recorded_by_name"],
                "voided": r["voided_at"] is not None,
                "can_void": r["voided_at"] is None
                and (can_configure or str(r["recorded_by"]) == str(tx.actor)),
            }
            for r in rows
        ],
        **({} if offset is None else {"total": tx.one(f"SELECT count(*) AS n {source}", args)["n"]}),
    }


def void(tx, reading_id, body):
    require_koi(tx)
    row = tx.one(
        "SELECT reading_id,unit_id,recorded_by FROM farm.koi_manual_readings WHERE organization_id=%s AND reading_id=%s",
        (tx.org, reading_id),
    )
    if not row:
        fail()
    tx.resource("unit", row["unit_id"])
    if str(row["recorded_by"]) != str(tx.actor) and CONFIGURE not in tx.permissions():
        fail("SCOPE_FORBIDDEN", "只有录入人或能改提醒设置的人可以作废这条读数", 403)

    def apply():
        # 已作废的再作废：保持原作废人和时间，照常回已作废
        tx.execute(
            """UPDATE farm.koi_manual_readings SET voided_at=clock_timestamp(),voided_by=%s
 WHERE organization_id=%s AND reading_id=%s AND voided_at IS NULL""",
            (tx.actor, tx.org, reading_id),
        )
        return {"reading_id": reading_id, "voided": True}

    return tx.command(f"koi-manual-void:{reading_id}", body, apply)


def latest(tx, unit_id) -> dict[str, dict]:
    """每个指标最近一条未作废的读数：{indicator: {value, measured_at}}。调用方自己先核权限与范围。"""
    rows = tx.all(
        """SELECT DISTINCT ON (indicator) indicator,value,measured_at FROM farm.koi_manual_readings
 WHERE organization_id=%s AND unit_id=%s AND voided_at IS NULL
 ORDER BY indicator, measured_at DESC, recorded_at DESC""",
        (tx.org, unit_id),
    )
    return {r["indicator"]: {"value": _number(r["value"]), "measured_at": r["measured_at"]} for r in rows}


def latest_many(tx, unit_ids) -> dict[str, dict[str, dict]]:
    """多口鱼池各指标最近一条未作废的读数（一次查询）：{unit_id: {indicator: {value, measured_at}}}。"""
    if not unit_ids:
        return {}
    rows = tx.all(
        """SELECT DISTINCT ON (unit_id, indicator) unit_id,indicator,value,measured_at
 FROM farm.koi_manual_readings WHERE organization_id=%s AND unit_id=ANY(%s::uuid[]) AND voided_at IS NULL
 ORDER BY unit_id, indicator, measured_at DESC, recorded_at DESC""",
        (tx.org, [str(u) for u in unit_ids]),
    )
    result: dict[str, dict[str, dict]] = {}
    for r in rows:
        result.setdefault(str(r["unit_id"]), {})[r["indicator"]] = {
            "value": _number(r["value"]), "measured_at": r["measured_at"]
        }
    return result


def points(tx, unit_id, indicator, time_from, time_to) -> list[dict]:
    """某指标在 [time_from, time_to] 内未作废的读数，按测量时间正序：[{value, measured_at}]。"""
    rows = tx.all(
        """SELECT value,measured_at FROM farm.koi_manual_readings
 WHERE organization_id=%s AND unit_id=%s AND indicator=%s AND voided_at IS NULL
   AND measured_at>=%s AND measured_at<=%s
 ORDER BY measured_at, recorded_at""",
        (tx.org, unit_id, indicator, time_from, time_to),
    )
    return [{"value": _number(r["value"]), "measured_at": r["measured_at"]} for r in rows]
