"""锦鲤通道：鱼池接上探头后自动开启默认预警线（每塘每指标只自动开启一次）。

- 公司默认值只是设置页上“未开启”的预填；锦鲤鱼池要求接上探头就有默认预警，所以例行任务每 10 分钟调一次
  seed_unit_items：对每口在用的塘，默认清单里“有探头读数、还没有提醒项、也没自动开启过”的指标，
  按锦鲤默认预警线（KOI_DEFAULT_LINES，与迁移 042 farm.alert_seed_defaults 的锦鲤分支同一组数）插入一行
  开启的提醒项，并记入 farm.koi_alert_seeded；
- 一律用锦鲤默认值，不读公司默认值（farm.alert_defaults）：水产养殖改成锦鲤的公司，公司默认值还是水产养殖的
  （如水温低于 15℃ 预警，冬天会一直报），也没有锦鲤专用的 5 个指标；公司默认值和已有提醒项都不动；
- 只写预警线（推小程序和服务号），严重线留空、不发短信；养殖场可在设置页自己加；
- 已有提醒项（养殖场自己配过）的指标只记一笔“已处理”，不改它；之后养殖场关掉或删掉，都不会被再次打开；
- 每塘提醒项不超过 12 项（与设置页保存上限一致），满了不再自动加；
- 非锦鲤公司直接返回 0。
"""

from __future__ import annotations

from decimal import Decimal

from . import alert_settings, koi_manual

CONFIGURE = "iot.alerts.configure"
# 锦鲤默认预警线：指标 → (预警下限, 预警上限, 持续分钟)，严重线一律留空。
# 与迁移 042 farm.alert_seed_defaults 锦鲤分支的 10 行逐一相同（tests/farm/test_koi_alerts_constants.py 核对）
KOI_DEFAULT_LINES = {
    41201: (Decimal("4"), Decimal("30"), 15),
    41206: (Decimal("5"), None, 5),
    41202: (Decimal("6.5"), Decimal("9.0"), 15),
    41207: (None, Decimal("0.25"), 30),
    41208: (None, Decimal("0.25"), 30),
    41212: (None, Decimal("80"), 30),
    41213: (Decimal("200"), Decimal("500"), 30),
    41210: (None, Decimal("5000"), 30),
    41203: (None, Decimal("20"), 30),
    41209: (None, Decimal("20000"), 30),
}
KOI_DEFAULT_METRICS = tuple(KOI_DEFAULT_LINES)
MAX_ITEMS_PER_UNIT = 12


def _has_reading(readings) -> bool:
    """“有探头读数”：探头已绑定且有质量合格的读数（与设置页的探头状态 OK 同一口径）。"""
    return alert_settings._probe(readings)[0] == "OK"


def seed_unit_items(tx) -> int:
    """给当前锦鲤公司的鱼池自动开启默认预警线，返回新开启的条数。"""
    if not koi_manual.is_koi(tx):
        return 0
    tx.require(CONFIGURE)
    # 整公司一把锁：两个例行任务进程不会同时补同一批
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"koi-alert-seed:{tx.org}",))
    units = [
        str(r["unit_id"])
        for r in tx.all(
            "SELECT unit_id FROM farm.production_units WHERE organization_id=%s AND status='ACTIVE' "
            "AND unit_type='POND' ORDER BY unit_id",
            (tx.org,),
        )
    ]
    if not units:
        return 0
    seeded = {
        (str(r["unit_id"]), r["metric_code"])
        for r in tx.all(
            "SELECT unit_id,metric_code FROM farm.koi_alert_seeded WHERE organization_id=%s "
            "AND unit_id=ANY(%s::uuid[])",
            (tx.org, units),
        )
    }
    existing: dict[str, set[int]] = {}
    for r in tx.all(
        "SELECT unit_id,metric_code FROM farm.alert_items WHERE organization_id=%s "
        "AND unit_id=ANY(%s::uuid[])",
        (tx.org, units),
    ):
        existing.setdefault(str(r["unit_id"]), set()).add(r["metric_code"])
    pending = [
        (unit_id, code)
        for unit_id in units
        for code in KOI_DEFAULT_METRICS
        if (unit_id, code) not in seeded
    ]
    if not pending:
        return 0
    readings = alert_settings._latest_readings(
        tx, sorted({u for u, _ in pending}), sorted({c for _, c in pending})
    )
    created = 0
    for unit_id, code in pending:
        if not _has_reading(readings.get((unit_id, code), [])):
            continue  # 还没接探头：下一轮再看
        configured = existing.setdefault(unit_id, set())
        if code not in configured:
            if len(configured) >= MAX_ITEMS_PER_UNIT:
                continue  # 这口塘提醒项已满：不记录，腾出位置后下一轮再开
            warn_low, warn_high, sustain_minutes = KOI_DEFAULT_LINES[code]
            # 与设置页保存同一把塘锁，并把这口塘的版本推进一格：设置页上打开着的旧表单再保存会提示
            # “刚被别人改过”，不会因为表单里没有这一行就悄悄删掉它
            tx.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"alert-items:{tx.org}:{unit_id}",)
            )
            version = tx.one(
                "SELECT coalesce(max(version),0) AS v FROM farm.alert_items "
                "WHERE organization_id=%s AND unit_id=%s",
                (tx.org, unit_id),
            )["v"]
            inserted = tx.one(
                """INSERT INTO farm.alert_items(organization_id,unit_id,metric_code,enabled,
 warn_low,warn_high,crit_low,crit_high,sustain_minutes,version,updated_by)
 VALUES(%s,%s,%s,true,%s,%s,NULL,NULL,%s,%s,%s)
 ON CONFLICT (organization_id,unit_id,metric_code) DO NOTHING RETURNING item_id""",
                (tx.org, unit_id, code, warn_low, warn_high, sustain_minutes, version + 1, tx.actor),
            )
            configured.add(code)
            created += 1 if inserted else 0
        tx.execute(
            "INSERT INTO farm.koi_alert_seeded(organization_id,unit_id,metric_code) VALUES(%s,%s,%s) "
            "ON CONFLICT DO NOTHING",
            (tx.org, unit_id, code),
        )
    return created
