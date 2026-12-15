"""承保基地 AI 分析报告第 1 期 Task 20：本机贯通测试（一条主流程 + 一条测试资料）。

走真实链路：后台建授权、填保险期 → 往东平两口塘灌 36 天“现场实测”水质读数、气象站读数（含一次雨量清零、
一段 3 小时中断）→ 按生产进程的方式（task_scopes.execute 取任务身份 → runtime_tasks.run_once('ai-reports')）
跑两轮 → 保险公司列表 / 下载 → 公司没开通时看不到 → 开通后后台重新生成 → 公司拿到的 PDF 里没有保险公司名字。
另一条：同样的读数标成测试资料 → 报告是 EMPTY，不出文件。
AI 开关保持关闭（服务上不装模型），报告照常出，小结和风险提示由程序按优先级列出、标“系统生成”。

前提：本地专用测试库，094–096 已提交
（迁移用例 test_ai_report_094/095/096 要另一个停在 077 的库，见验收记录）。
造数：盒子、测点、测点绑定、读数用属主连接直接写（照 test_insurer_monitor_postgres）；
气象来源版本要早于读数，用 replica 跳过修订外键直接写（照 test_ai_report_095_postgres）。
名称、手机号都是随机假值。"""

import hashlib
import json
import math
import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4

import pdfplumber
import pytest
from insurer_scene import _cmd, as_platform, grant, ins, platform, scene  # noqa: F401
from people_scene import PREFIX, owner
from psycopg.types.json import Jsonb
from test_ai_report_company_postgres import _list as company_list
from test_ai_report_company_postgres import download as company_download
from test_ai_report_company_postgres import enable_company
from test_collection_postgres import activate_synthetic_gateway

from huahai_iot_farm import runtime_tasks, task_scopes
from huahai_iot_farm.ai_report_periods import LOCAL, _add_months, due_months, month_period
from huahai_iot_farm.ai_report_standards import DISCLAIMER

INS = "/api/iot/farm/v1/insurer"
ALL = ["PROFILE", "READINGS", "DEVICES", "ALERTS", "AI", "RECORDS", "PHOTOS", "DOCUMENTS", "WEATHER"]
PHONE = re.compile(r"1[3-9]\d{9}")
STEP = timedelta(minutes=30)
DAYS = 36  # 期初前一天中午起灌 36 天：覆盖第 1 个月全部和第 2 个月开头几天
WATER = [("do", 41206, "mg/L", "溶解氧"), ("temp", 41201, "℃", "水温"), ("ph", 41202, "—", "pH")]
WEATHER = [
    ("air", 41101, "℃", "气温"),
    ("hum", 41102, "%", "湿度"),
    ("wind", 41104, "m/s", "风速"),
    ("dir", 41115, "°", "风向"),
    ("rain", 41117, "mm", "雨量"),
]


def _ms(at):
    return int(at.timestamp() * 1000)


def _gateway(c, station, author, asset, point, channels):
    """一个合成盒子：一台设备 channels=[(key, 指标, 单位, 名称)]，返回 (gateway_id, config)。"""
    gw = str(uuid4())
    c.execute(
        "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no,auth_status)"
        " VALUES(%s,%s,%s,%s,%s,'PENDING')",
        (gw, station, "E2E-" + gw[:8], "e2e-" + gw, "COLLECTION-SYNTHETIC-" + gw),
    )
    activate_synthetic_gateway(c, gw, author)
    config = {
        "schema": "HH-CONFIG-v1",
        "revision": 1,
        "node_id": "e2e-" + gw,
        "buses": [{"bus_id": "rs485-1", "kind": "MODBUS_RTU", "port": "UART1", "baudrate": 9600}],
        "devices": [
            {
                "asset_id": asset + "-" + gw[:8],
                "point_id": point,
                "bus_id": "rs485-1",
                "modbus_address": 3,
                "enabled": True,
                "channels": [
                    {
                        "channel_id": f"{key}-{gw[:8]}",
                        "channel_key": key,
                        "binding_revision": 1,
                        "enabled": True,
                    }
                    for key, _, _, _ in channels
                ],
                "template": {
                    "template_id": "synthetic-e2e",
                    "version": 1,
                    "outputs": [
                        {"channel_key": key, "metric_code": code, "unit": unit}
                        for key, code, unit, _ in channels
                    ],
                },
            }
        ],
    }
    raw = json.dumps(config, separators=(",", ":"), ensure_ascii=False)
    sha = hashlib.sha256(raw.encode()).hexdigest()
    c.execute(
        "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,"
        "canonical_payload,payload_hash,created_by,created_at) VALUES(%s,1,%s,%s,%s,%s,%s,%s)",
        (gw, config["node_id"], station, raw, sha, author, datetime.now(LOCAL) - timedelta(days=90)),
    )
    c.execute(
        "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,"
        "reported_hash,sync_status) VALUES(%s,1,1,%s,'APPLIED')",
        (gw, sha),
    )
    return gw, config


def _rows(gw, station, config, channels, times, value_of, test_only):
    device = config["devices"][0]
    for at in times:
        for index, (key, code, unit, name) in enumerate(channels):
            value = value_of(key, at)
            if value is None:
                continue
            frozen = {
                "gateway_id": gw,
                "station_id": station,
                "node_id": config["node_id"],
                "config_epoch": 1,
                "config_revision": 1,
                "binding_revision": 1,
                "asset_id": device["asset_id"],
                "point_id": device["point_id"],
                "channel_id": device["channels"][index]["channel_id"],
                "metric_code": code,
                "unit": unit,
                "value": value,
                "quality": "GOOD",
                "calibration_state": "VERIFIED",
                "control_eligible": True,
                "source_type": "DEVICE",
                "interval_seconds": 1800,
                "metric_name": name,
            }
            if test_only:
                frozen.update(test_only=True, data_truth="TEST_ONLY")
            event, observed = str(uuid4()), _ms(at)
            yield (
                event,
                gw,
                station,
                event,
                "a" * 64,
                Jsonb(frozen),
                hashlib.sha256((gw + event).encode()).hexdigest(),
                observed,
                observed,
            )


def _insert(c, rows):
    with c.cursor() as cur:
        cur.executemany(
            "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
            "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
            "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
            list(rows),
        )


def seed_readings(ins, insured_from, *, test_only=False):  # noqa: F811
    """东平两口塘各一个水质盒子（溶解氧 / 水温 / pH）、
    东平一个气象站盒子（气温 / 湿度 / 风速 / 风向 / 累计雨量），
    每 30 分钟一条。期初第 9 天 08–14 点下 36 mm（大雨），第 4 天下 2 mm（小雨），
    第 19 天 03:00 雨量计清零后又下 4 mm；第 12 天 10:00–13:00 所有盒子中断 3 小时。返回大雨那一天。"""
    start = datetime.combine(insured_from - timedelta(days=1), time(12), tzinfo=LOCAL)
    outage = (
        datetime.combine(insured_from + timedelta(days=12), time(10), tzinfo=LOCAL),
        datetime.combine(insured_from + timedelta(days=12), time(13), tzinfo=LOCAL),
    )
    times = [start + STEP * n for n in range(DAYS * 48)]
    times = [t for t in times if not outage[0] <= t < outage[1]]
    heavy = insured_from + timedelta(days=9)
    light = insured_from + timedelta(days=4)
    reset_at = datetime.combine(insured_from + timedelta(days=19), time(3), tzinfo=LOCAL)

    def rain_total(at):
        """计数器读数：清零前累计，清零后从 0 重新累计。"""

        def ramp(day, begin, hours, mm):
            lo = datetime.combine(day, time(begin), tzinfo=LOCAL)
            return Decimal(mm) * Decimal(min(max((at - lo).total_seconds() / 3600, 0), hours)) / hours

        after = ramp(insured_from + timedelta(days=19), 5, 2, 4)
        if at >= reset_at:
            return after
        return ramp(light, 8, 2, 2) + ramp(heavy, 8, 6, 36)

    def water(seed):
        def value_of(key, at):
            h = at.timestamp() / 3600
            if key == "do":
                return round(6.5 + 1.5 * math.sin(h / 24 * 2 * math.pi + seed), 2)
            if key == "temp":
                return round(24 + 2 * math.sin(h / 24 * 2 * math.pi), 1)
            return round(7.5 + 0.2 * math.sin(h / 12 * math.pi + seed), 2)

        return value_of

    def weather(key, at):
        h = at.timestamp() / 3600
        return {
            "air": round(23 + 5 * math.sin(h / 24 * 2 * math.pi), 1),
            "hum": round(80 + 8 * math.sin(h / 24 * 2 * math.pi + 1), 1),
            "wind": round(3 + 2 * math.sin(h / 6), 1),
            "dir": int(h * 7) % 360,
            "rain": float(round(rain_total(at), 1)),
        }[key]

    author = ins.admin
    with platform() as c:
        # 线上公司都已开通养殖功能；任务身份和任务公司范围（runtime_task_scopes）只认开通了的公司
        c.execute(
            "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
            "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp()) ON CONFLICT DO NOTHING",
            (ins.station, ins.org),
        )
        for seed, unit in enumerate((ins.pond_a, ins.pond_b)):
            point = str(uuid4())
            c.execute(
                "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
                (point, ins.station, f"联调水质测点{seed + 1}", author),
            )
            gw, config = _gateway(c, ins.station, author, "water", point, WATER)
            c.execute(
                "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from)"
                " VALUES(%s,%s,%s,%s,%s)",
                (ins.org, ins.station, unit, point, start - timedelta(days=2)),
            )
            _insert(c, _rows(gw, ins.station, config, WATER, times, water(seed), test_only))
        point = str(uuid4())
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
            (point, ins.station, "联调气象测点", author),
        )
        gw, config = _gateway(c, ins.station, author, "weather", point, WEATHER)
        _insert(c, _rows(gw, ins.station, config, WEATHER, times, weather, test_only))
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：气象来源版本要早于读数
        c.execute(
            "INSERT INTO farm.alert_weather_source_versions(organization_id,station_id,version,"
            "observed_point_ids,location_proof,station_snapshot,record_id,updated_by,updated_at,revision_id,"
            "reason) VALUES(%s,%s,1,ARRAY[%s::uuid],'{}','{}',gen_random_uuid(),gen_random_uuid(),%s,"
            "gen_random_uuid(),'联调共用气象站')",
            (ins.org, ins.station, point, start - timedelta(days=2)),
        )
        c.execute("SET LOCAL session_replication_role=origin")
    return heavy


def pin_clock(monkeypatch):
    """整个用例只取一次“现在”，排期时钟钉在这一刻：避免跑到北京时间 06:00 前后，
    前几轮和后几轮对“第 2 个月是否到期”看法不一样。
    （数据库里 farm.ai_report_enqueue 只拒绝“期末不早于今天”的期；第 2 个月昨天就结束了，
    数据库时钟不决定它到不到期；领任务不看到期。所以只钉排期时钟就够。）"""
    now = datetime.now(LOCAL)
    monkeypatch.setattr(runtime_tasks, "_ai_schedule_clock", lambda: now)
    return now


def insured_two_months_ago(now):
    today = now.date()
    insured_from = _add_months(today, -2)
    return insured_from, _add_months(insured_from, 12) - timedelta(days=1)


def run_round(ins, monkeypatch):  # noqa: F811
    """按生产进程的方式跑一轮：取这家公司的任务身份 → runtime_tasks.run_once('ai-reports')。
    每轮都先清掉进程内的排期节流，让两轮都真的排一次期。"""
    monkeypatch.setattr(runtime_tasks, "_ai_schedule_last", {})
    service = ins.app.state.farm_service
    assert getattr(service, "ai_report_provider", None) is None  # AI 开关保持关闭
    return task_scopes.execute(
        service,
        {"organization_id": ins.org, "station_id": None},
        lambda actor, company, station: runtime_tasks.run_once(
            service, "ai-reports", interval_seconds=60, actor_id=actor, company_id=company
        ),
    )


def reports(ins):  # noqa: F811
    with owner() as c:
        return c.execute(
            "SELECT r.report_id::text,r.period_kind,r.period_index,r.period_start,r.period_end,r.state,"
            "r.latest_version,(SELECT count(*) FROM farm.ai_report_versions v WHERE v.report_id=r.report_id) "
            "AS versions FROM farm.ai_reports r WHERE r.organization_id=%s ORDER BY r.period_index",
            (ins.org,),
        ).fetchall()


def pdf_text(content):
    import io

    with pdfplumber.open(io.BytesIO(content)) as pdf:
        return "".join(page.extract_text() or "" for page in pdf.pages)


def insurer_download(ins, report):  # noqa: F811
    access = ins.client.post(f"{INS}/ai-reports/{report}/access")
    assert access.status_code == 200, access.text
    issued = access.json()["data"]
    got = ins.client.get(issued["url"], headers=issued["headers"])
    assert got.status_code == 200 and got.content.startswith(b"%PDF")
    return got.content


def test_full_flow_from_readings_to_insurer_and_company_pdf(ins, monkeypatch):  # noqa: F811
    now = pin_clock(monkeypatch)
    insured_from, insured_until = insured_two_months_ago(now)
    grant(ins, [ins.pond_a, ins.pond_b], ALL, insured=(insured_from, insured_until))
    heavy = seed_readings(ins, insured_from)

    # ── 任务跑两轮：两轮都排期，各领一条任务 ──
    first, second = run_round(ins, monkeypatch), run_round(ins, monkeypatch)
    # 第 2 个月昨天结束：北京时间今天 06:00 以后才到期（钉住的时刻在 06:00 前后两种都对，整个用例口径一致）
    due = [p.index for p in due_months(insured_from, insured_until, now)]
    assert due in ([1], [1, 2])
    assert first["processed"] is True and second["processed"] is (due == [1, 2])
    rows = reports(ins)
    month1 = month_period(insured_from, insured_until, 1)
    one = [r for r in rows if r["period_kind"] == "MONTH" and r["period_index"] == 1]
    assert len(one) == 1  # 没有重复
    one = one[0]
    assert (one["period_start"], one["period_end"]) == (month1.start, month1.end)  # 期次日期按保险期
    assert one["state"] == "READY" and one["latest_version"] == 1 and one["versions"] == 1
    # 到期的各期都排上了、都出了；同一期只有一行
    assert [r["period_index"] for r in rows] == due and all(r["state"] == "READY" for r in rows)
    # 再跑一轮：不新建报告、不新增版本
    run_round(ins, monkeypatch)
    assert [(r["report_id"], r["latest_version"], r["versions"]) for r in reports(ins)] == [
        (r["report_id"], r["latest_version"], r["versions"]) for r in rows
    ]

    # ── 保险公司：列表里有它，能下载 ──
    listed = ins.client.get(f"{INS}/ai-reports").json()["data"]["items"]
    [group] = listed
    assert group["station_id"] == str(ins.station)
    month_items = {item["report_id"]: item for item in group["MONTH"]}
    assert one["report_id"] in month_items
    assert month_items[one["report_id"]]["period_label"].endswith("（保险期第 1 个月）")
    text = pdf_text(insurer_download(ins, one["report_id"]))
    assert DISCLAIMER in text  # 固定句
    # AI 关闭照常出：程序按优先级列结论，标“系统生成”；大雨是严重项，一定列出
    assert "本期未生成 AI 解读" not in text and "系统生成" in text
    assert "本期未经 AI 挑选" in text and "AI 挑选" not in text.replace("本期未经 AI 挑选", "")
    assert "本期日雨量为大雨的有 1 天" in text
    # 雨量：小雨 2 + 大雨 36 + 清零后 4 = 42 mm；大雨那一天写出来
    assert f"大雨 1 天（{heavy:%m-%d}，36.0 mm）" in text and "42.0 mm" in text
    # 3 小时中断那天完整率低于 95%
    assert f"{insured_from + timedelta(days=12):%m-%d} 完整率低于 95%" in text
    # 缺数据写“无数据”：塘表里品种、面积两格（没登记），养殖记录（没登记）
    lines = text.splitlines()
    for pond in ("东平基地1号塘", "东平基地2号塘"):
        assert any(line.startswith(f"{pond} 无数据 无数据 ") for line in lines), pond
    assert "养殖记录：无数据" in text
    # 水质表：造数 溶解氧 6.5+1.5·sin、水温 24+2·sin、pH 7.5+0.2·sin → 平均 / 最低、范围（两口塘各一行）
    days = (month1.end - month1.start).days + 1  # 第 1 期天数（随跑测试的日期是 30 或 31 天）
    water = [line for line in lines if line.startswith(f"{days} 天 ")]
    assert water == [f"{days} 天 6.5 / 5.0 {days} / {days} 天 无 22.0–26.0 7.3–7.7"] * 2, water
    assert ins.insurer["name"] in text
    assert not PHONE.search(text)

    # ── 养殖公司：没开通时列表为空 ──
    assert company_list(ins.farm, ins.org) == {"enabled": False, "can_download": True, "items": []}

    # ── 开通后后台重新生成：出第 2 版，带公司版 ──
    enable_company(ins, ins.org)
    as_platform(
        ins, "SELECT admin_rpc.insurer_ai_report_regenerate(%s,%s::jsonb)", (one["report_id"], _cmd())
    )
    assert run_round(ins, monkeypatch)["processed"] is True
    again = {r["report_id"]: r for r in reports(ins)}[one["report_id"]]
    assert again["state"] == "READY" and again["latest_version"] == 2 and again["versions"] == 2
    data = company_list(ins.farm, ins.org)
    assert data["enabled"] is True
    [item] = [x for x in data["items"] if x["report_id"] == one["report_id"]]
    assert item["version"] == 2 and item["report_no"].startswith("AIC-")
    got = company_download(ins.farm, ins.org, item["asset_id"])
    assert got.status_code == 200 and got.content.startswith(b"%PDF")
    company_text = pdf_text(got.content)
    assert ins.insurer["name"] not in company_text and "AIR-" not in company_text
    assert DISCLAIMER in company_text and f"大雨 1 天（{heavy:%m-%d}，36.0 mm）" in company_text
    assert not PHONE.search(company_text)
    # 保险公司那边拿到的是第 2 版
    assert "第 2 版" in pdf_text(insurer_download(ins, one["report_id"]))


def test_same_readings_marked_test_only_give_empty_report(ins, monkeypatch):  # noqa: F811
    now = pin_clock(monkeypatch)
    insured_from, insured_until = insured_two_months_ago(now)
    grant(ins, [ins.pond_a, ins.pond_b], ALL, insured=(insured_from, insured_until))
    seed_readings(ins, insured_from, test_only=True)
    run_round(ins, monkeypatch)
    run_round(ins, monkeypatch)
    rows = reports(ins)
    assert [r["period_index"] for r in rows] == [
        p.index for p in due_months(insured_from, insured_until, now)
    ]
    assert all(r["state"] == "EMPTY" and r["latest_version"] is None and r["versions"] == 0 for r in rows)
    # 保险公司列表里没有可下载的报告
    for group in ins.client.get(f"{INS}/ai-reports").json()["data"]["items"]:
        assert group["MONTH"] == []
    with owner() as c:
        assert (
            c.execute(
                "SELECT count(*) AS n FROM farm.media_assets WHERE organization_id=%s "
                "AND upload_purpose IN ('AI_REPORT_INSURER','AI_REPORT_COMPANY')",
                (ins.org,),
            ).fetchone()["n"]
            == 0
        )


@pytest.fixture(autouse=True)
def weather_metrics():
    """气象读数要在平台指标目录（iot.runtime_metric_catalog）里登记过才收；线上早已登记，本机测试库是空表。
    缺哪个补哪个（照 004 的 pre-004 快照写法，ACTIVE / EFFECTIVE），用例结束删掉自己补的，不影响别的用例。
    """
    from huahai_iot.metrics import METRIC_REGISTRY

    assert PREFIX  # people_scene 的接口前缀（公司接口 helper 用到）
    added = []
    with owner() as c:
        # 版本表强制行级安全，“当前版本须一致”的触发器在新登记时看不到刚写的版本（线上走后台审批流程）；
        # 这里只为造数，用 replica 跳过触发器
        c.execute("SET LOCAL session_replication_role=replica")
        for _, code, unit, _ in WEATHER:
            if c.execute("SELECT 1 FROM iot.metric_definitions WHERE code=%s", (code,)).fetchone():
                continue
            name = METRIC_REGISTRY[code].name
            version = c.execute(
                "INSERT INTO iot.metric_definition_versions(code,version_no,direction_domain,name,unit,"
                "value_type,registry_status,protocol_version,source_document_ref,snapshot_hash,status,"
                "approved_at,effective_at) "
                "VALUES(%s,1,'STATION_REPORT',%s,%s,'NUMBER','ACTIVE','v2.1',"
                "'pre-004 runtime snapshot; requires source reconciliation',%s,'EFFECTIVE',now(),now()) "
                "RETURNING version_id",
                (code, name, unit, hashlib.sha256(f"e2e-{code}".encode()).hexdigest()),
            ).fetchone()["version_id"]
            c.execute(
                "INSERT INTO iot.metric_definitions(code,name,unit,value_type,registry_status,"
                "current_version_id) "
                "VALUES(%s,%s,%s,'NUMBER','ACTIVE',%s)",
                (code, name, unit, version),
            )
            added.append(code)
        c.execute("SET LOCAL session_replication_role=origin")
    yield
    if added:
        with owner() as c:
            # 版本表有“不许删”触发器：只有删本用例补的版本行时用 replica 跳过
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute("DELETE FROM iot.metric_definition_versions WHERE code=ANY(%s)", (added,))
            # 指标登记照常删（origin）：告警、传感器、观测事件等还引用着就报外键错，不会悄悄删
            c.execute("SET LOCAL session_replication_role=origin")
            c.execute("DELETE FROM iot.metric_definitions WHERE code=ANY(%s)", (added,))
